"""LLM Service - Unified interface for Ollama, OpenAI, and Anthropic."""
import json
import logging
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from threading import Lock, local
from time import monotonic
from urllib.parse import urlparse

import requests
from tenacity import (
    retry,
    retry_if_exception,
    retry_if_not_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from src.config.settings import settings
from src.utils.http_json import read_json_object, reject_redirect
from src.utils.redact import redact_url
from src.utils.urls import public_web_link

# Without a timeout a hung Ollama server blocks the pipeline forever, and the
# @retry wrapper never fires because the call simply never returns.
OLLAMA_PROBE_TIMEOUT = 10        # seconds, connection test only
OLLAMA_GENERATE_TIMEOUT = 300    # seconds, local generation can be slow
MAX_OLLAMA_JSON_BYTES = 8 * 1024 * 1024

logger = logging.getLogger(__name__)
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_LOCAL_PROVIDER_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "host.docker.internal"})

# Rough characters-per-token ratio used for prompt budgeting.
CHARS_PER_TOKEN = 4

# Requests in flight when LLM_CONCURRENCY is 0. A local Ollama server answers one
# request at a time unless OLLAMA_NUM_PARALLEL says otherwise, so queueing more
# there only eats into their timeout.
DEFAULT_CLOUD_CONCURRENCY = 8
DEFAULT_OLLAMA_CONCURRENCY = 1

# Calls of a batch that may fail at the provider before the rest is skipped
MAX_PROVIDER_FAILURES = 3

# Client errors worth another attempt: timeout, conflict, rate limit.
RETRYABLE_CLIENT_ERRORS = frozenset({408, 409, 429})

OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"
LOCAL_EMBEDDING_MODEL = "all-mpnet-base-v2"
LOCAL_EMBEDDING_DEVICE = "cpu"  # CPU only, to avoid GPU memory overflow

_local_embedding_model = None
_local_embedding_lock = Lock()


@dataclass
class TokenUsage:
    """Tokens actually billed, as reported by the provider.

    Every provider used here returns real counts; the pipeline previously
    discarded them and fell back to a characters/4 estimate, which is the one
    number you cannot tune against because it never reflects what was charged.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    calls: int = 0
    cached_tokens: int = 0  # part of prompt_tokens, read from the provider's cache at a discount

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0) -> None:
        self.prompt_tokens += int(prompt_tokens or 0)
        self.completion_tokens += int(completion_tokens or 0)
        self.cached_tokens += int(cached_tokens or 0)
        self.calls += 1

    def as_dict(self) -> dict:
        data = asdict(self)
        data['total_tokens'] = self.total_tokens
        return data


def _get_local_embedding_model():
    """Load the local sentence-transformer once and reuse it.

    Constructing SentenceTransformer reads a few hundred MB from disk, so
    building it per call turned every embedding into a model load.
    """
    global _local_embedding_model

    if _local_embedding_model is None:
        with _local_embedding_lock:
            if _local_embedding_model is None:
                from sentence_transformers import SentenceTransformer

                logger.info(
                    "Loading SentenceTransformer %s on %s",
                    LOCAL_EMBEDDING_MODEL,
                    LOCAL_EMBEDDING_DEVICE,
                )
                _local_embedding_model = SentenceTransformer(
                    LOCAL_EMBEDDING_MODEL
                ).to(LOCAL_EMBEDDING_DEVICE)

    return _local_embedding_model


def normalize_openai_base_url(base_url: str | None) -> str:
    """Use the official endpoint only when no custom endpoint was specified."""
    if not base_url:
        return DEFAULT_OPENAI_BASE_URL

    normalized = base_url.strip()
    if not normalized:
        return DEFAULT_OPENAI_BASE_URL

    if not public_web_link(normalized):
        raise ValueError("OPENAI_BASE_URL must be an HTTP(S) URL without embedded credentials")
    parsed = urlparse(normalized)
    if parsed.scheme == "http" and parsed.hostname not in _LOCAL_PROVIDER_HOSTS:
        raise ValueError("OPENAI_BASE_URL requires HTTPS for remote endpoints")
    if parsed.query or parsed.fragment:
        raise ValueError("OPENAI_BASE_URL must not contain a query or fragment")

    return normalized


def _http_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _is_worth_retrying(exc: BaseException) -> bool:
    """False for requests the provider will reject again, such as a bad API key."""
    status = _http_status(exc)
    return status is None or not 400 <= status < 500 or status in RETRYABLE_CLIENT_ERRORS


# Current Claude models think before they answer, and that counts towards
# max_tokens. Without the extra room a long analysis ends before its answer.
ANTHROPIC_THINKING_ALLOWANCE = 8192

# Seconds. The client waits 10 minutes by default and repeats the request on top of
# our own retries, so one hanging call could block the pipeline for over an hour.
ANTHROPIC_TIMEOUT = 120.0

# Older models that reject the effort setting with a 400
ANTHROPIC_MODELS_WITHOUT_EFFORT = ("claude-3", "claude-haiku-4", "claude-sonnet-4-5", "claude-sonnet-4-0")


# The default of 5 minutes ends before the next pipeline iteration starts. Every
# read renews the hour, so a steady trickle of articles keeps the cache filled.
ANTHROPIC_CACHE = {"type": "ephemeral", "ttl": "1h"}


class UnusableReplyError(ValueError):
    """The model answered, but without text to work with. Retrying does not help."""


class LLMService:
    """
    Unified LLM service supporting multiple providers:
    - Ollama (local)
    - OpenAI (GPT-3.5/GPT-4)
    - Anthropic (Claude)
    """

    def __init__(self, provider: str | None = None):
        """
        Initialize LLM service.

        Args:
            provider: LLM provider ("ollama", "openai", "anthropic").
                     If None, uses settings.llm_provider
        """
        self.provider = provider or settings.llm_provider
        self.temperature = settings.default_temperature
        self.max_tokens = settings.max_tokens

        # Billed-token accounting. `usage` accumulates for the life of the
        # process; `last_usage` describes the most recent call, so a caller
        # can attribute cost to the record it just produced.
        self.usage = TokenUsage()
        self.last_usage = None
        self._usage_lock = Lock()

        logger.info(f"Initialized LLM service with provider: {self.provider}")

        # Initialize provider-specific clients
        if self.provider == "openai":
            try:
                import os

                import httpx
                from openai import OpenAI

                openai_base_url = normalize_openai_base_url(settings.openai_base_url)

                # Configure OpenAI client with timeout and proxy support
                client_kwargs = {
                    "api_key": settings.openai_api_key,
                    "base_url": openai_base_url,
                    "timeout": 60.0,  # 60 second timeout
                }

                if openai_base_url != DEFAULT_OPENAI_BASE_URL:
                    logger.info(f"Using custom OpenAI base URL: {redact_url(openai_base_url)}")
                else:
                    logger.info("Using default OpenAI base URL")

                # Check proxy configuration
                http_proxy = os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
                https_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")

                # Detect invalid proxy configurations (e.g., discard port 9)
                invalid_proxy_ports = [9]  # Port 9 is discard port
                use_proxy = True

                if http_proxy or https_proxy:
                    # Check if proxy points to invalid port
                    for proxy_url in [http_proxy, https_proxy]:
                        if proxy_url:
                            try:
                                parsed = urlparse(proxy_url)
                                if parsed.port in invalid_proxy_ports:
                                    logger.warning("Invalid proxy configuration: %s uses the discard port", redact_url(proxy_url))
                                    logger.warning("Disabling proxy usage. Set correct proxy or unset HTTP_PROXY/HTTPS_PROXY if no proxy needed.")
                                    use_proxy = False
                                    break
                            except Exception:
                                pass

                    if use_proxy:
                        logger.info(
                            "Proxy detected: HTTP_PROXY=%s, HTTPS_PROXY=%s",
                            redact_url(http_proxy), redact_url(https_proxy),
                        )

                client_kwargs["http_client"] = httpx.Client(
                    timeout=60.0, trust_env=use_proxy, follow_redirects=False,
                )
                if not use_proxy:
                    logger.info("Proxy disabled due to invalid configuration")

                self.openai_client = OpenAI(**client_kwargs)
                self.model = settings.openai_model
                logger.info(f"OpenAI client initialized with model: {self.model}")
            except ImportError:
                logger.error("OpenAI library not installed. Run: pip install openai")
                raise
            except Exception as e:
                logger.error("Failed to initialize OpenAI client (%s)", type(e).__name__)
                raise

        elif self.provider == "anthropic":
            try:
                from anthropic import Anthropic, DefaultHttpxClient

                # The SDK normally follows redirects. Only send prompts and keys to the configured endpoint.
                self.anthropic_client = Anthropic(
                    api_key=settings.anthropic_api_key,
                    timeout=ANTHROPIC_TIMEOUT,
                    http_client=DefaultHttpxClient(timeout=ANTHROPIC_TIMEOUT, follow_redirects=False),
                )
                self.model = settings.anthropic_model
            except ImportError:
                logger.error("Anthropic library not installed. Run: pip install anthropic")
                raise

        elif self.provider == "ollama":
            self.ollama_base_url = settings.ollama_base_url
            self.model = settings.ollama_model
            # Test connection
            self._test_ollama_connection()

        else:
            raise ValueError(f"Unknown LLM provider: {self.provider}")

    # Kept per thread: with parallel calls a shared value would attribute one
    # article's tokens to another.
    _thread_state = local()

    @property
    def last_usage(self) -> dict | None:
        """Billed tokens of the calling thread's most recent call."""
        return getattr(self._thread_state, "last_usage", None)

    @last_usage.setter
    def last_usage(self, value: dict | None) -> None:
        self._thread_state.last_usage = value

    @property
    def concurrency(self) -> int:
        """How many requests to keep in flight."""
        if settings.llm_concurrency:
            return settings.llm_concurrency
        return DEFAULT_OLLAMA_CONCURRENCY if self.provider == "ollama" else DEFAULT_CLOUD_CONCURRENCY

    def _record_usage(self, prompt_tokens, completion_tokens, cached_tokens=0) -> dict:
        """Record one call's billed tokens and return them.

        ``prompt_tokens`` is the whole prompt, including ``cached_tokens``.
        """
        record = {
            'provider': self.provider,
            'model': self.model,
            'prompt_tokens': int(prompt_tokens or 0),
            'completion_tokens': int(completion_tokens or 0),
            'cached_tokens': int(cached_tokens or 0),
        }
        record['total_tokens'] = record['prompt_tokens'] + record['completion_tokens']

        with self._usage_lock:
            self.usage.add(
                record['prompt_tokens'], record['completion_tokens'], record['cached_tokens']
            )
            self.last_usage = record

        logger.debug(
            "LLM call used %d prompt + %d completion tokens (%s/%s)",
            record['prompt_tokens'],
            record['completion_tokens'],
            record['provider'],
            record['model'],
        )
        return record

    def get_usage(self) -> dict:
        """Cumulative billed tokens since the last reset."""
        with self._usage_lock:
            return self.usage.as_dict()

    def reset_usage(self) -> dict:
        """Zero the cumulative counters, returning what they held."""
        with self._usage_lock:
            previous = self.usage.as_dict()
            self.usage = TokenUsage()
            self.last_usage = None
        return previous

    def _ollama_json(self, method: str, path: str, timeout: int, payload: dict | None = None) -> dict:
        url = f"{self.ollama_base_url.rstrip('/')}{path}"
        # Keep prompts sent to local servers off environment-configured proxies.
        local_endpoint = urlparse(url).hostname in _LOCAL_PROVIDER_HOSTS
        proxies = {"http": "", "https": "", "all": ""} if local_endpoint else None
        deadline = monotonic() + timeout
        with requests.request(
            method, url, json=payload, timeout=timeout, allow_redirects=False, stream=True,
            proxies=proxies, hooks={"response": reject_redirect},
        ) as response:
            response.raise_for_status()
            try:
                return read_json_object(response, max_bytes=MAX_OLLAMA_JSON_BYTES, deadline=deadline)
            except (ValueError, RecursionError):
                raise requests.RequestException("Ollama returned invalid or oversized JSON.") from None

    def _test_ollama_connection(self):
        """Test connection to Ollama server."""
        try:
            models = self._ollama_json("GET", "/api/tags", OLLAMA_PROBE_TIMEOUT).get("models", [])
            logger.info(f"Connected to Ollama. Available models: {[m['name'] for m in models]}")
        except Exception as e:
            logger.error("Failed to connect to Ollama at %s (%s)", redact_url(self.ollama_base_url), type(e).__name__)
            logger.error("Make sure Ollama is running: ollama serve")

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        # The same prompt gets the same refusal, and every attempt is billed
        retry=retry_if_not_exception_type(UnusableReplyError)
        & retry_if_exception(_is_worth_retrying),
        reraise=True,  # the actual error, not a bare RetryError
    )
    def generate(
        self,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        cached_prefix: str | None = None,
    ) -> str:
        """
        Generate text using the configured LLM provider.

        Args:
            prompt: User prompt
            system_prompt: System prompt (instructions)
            temperature: Sampling temperature (overrides default)
            max_tokens: Max tokens to generate (overrides default)
            json_mode: Ask the provider to constrain output to valid JSON.
                Supported natively by OpenAI and Ollama; ignored elsewhere.
            cached_prefix: Start of ``prompt`` that further calls will repeat.
                Claude caches only what is marked; the others ignore this.

        Returns:
            Generated text
        """
        temp = temperature if temperature is not None else self.temperature
        tokens = max_tokens if max_tokens is not None else self.max_tokens

        try:
            if self.provider == "ollama":
                return self._generate_ollama(prompt, system_prompt, temp, tokens, json_mode)
            elif self.provider == "openai":
                return self._generate_openai(prompt, system_prompt, temp, tokens, json_mode)
            elif self.provider == "anthropic":
                return self._generate_anthropic(prompt, system_prompt, tokens, cached_prefix)
            # Falling through returned None, which callers then tried to parse.
            raise ValueError(f"Unknown LLM provider: {self.provider}")
        except Exception as e:
            logger.error("Error generating text with %s (%s)", self.provider, type(e).__name__)
            raise

    def _generate_ollama(
        self,
        prompt: str,
        system_prompt: str | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool = False,
    ) -> str:
        """Generate text using Ollama."""
        # Build the full prompt
        full_prompt = prompt
        if system_prompt:
            full_prompt = f"{system_prompt}\n\n{prompt}"

        payload = {
            "model": self.model,
            "prompt": full_prompt,
            "stream": False,
            # Sampling parameters are only read from "options"; at the top
            # level Ollama ignores them and uses the model's default.
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens
            }
        }
        if json_mode:
            # Constrains decoding to valid JSON, which removes the need to
            # repair the response with regular expressions afterwards.
            payload["format"] = "json"

        result = self._ollama_json("POST", "/api/generate", OLLAMA_GENERATE_TIMEOUT, payload)
        self._record_usage(
            result.get("prompt_eval_count", 0), result.get("eval_count", 0)
        )
        return result.get("response", "")

    def _generate_openai(
        self,
        prompt: str,
        system_prompt: str | None,
        temperature: float,
        max_tokens: int,
        json_mode: bool = False,
    ) -> str:
        """Generate text using OpenAI."""
        messages = []

        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        messages.append({"role": "user", "content": prompt})

        request_kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            # Guarantees syntactically valid JSON, so a malformed reply can no
            # longer waste a whole call.
            request_kwargs["response_format"] = {"type": "json_object"}

        try:
            response = self.openai_client.chat.completions.create(**request_kwargs)

            usage = getattr(response, "usage", None)
            self._record_usage(
                getattr(usage, "prompt_tokens", 0),
                getattr(usage, "completion_tokens", 0),
                getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0),
            )

            return response.choices[0].message.content
        except Exception as e:
            error_msg = str(e)
            logger.error("OpenAI API error (%s)", type(e).__name__)

            # Provide helpful error messages
            if "Connection error" in error_msg or "10061" in error_msg:
                logger.error("Connection to OpenAI API failed. Possible causes:")
                logger.error("  1. Proxy/Network issue - check HTTP_PROXY/HTTPS_PROXY environment variables")
                logger.error("  2. Firewall blocking connection")
                logger.error("  3. OpenAI API endpoint unreachable")
                logger.error("  4. Check OPENAI_BASE_URL in .env.local if using custom endpoint")

            raise

    def _generate_anthropic(
        self,
        prompt: str,
        system_prompt: str | None,
        max_tokens: int,
        cached_prefix: str | None = None,
    ) -> str:
        """Generate text using Anthropic Claude.

        Takes no temperature: current models reject it with a 400.
        """
        request_kwargs = {"system": system_prompt} if system_prompt else {}
        if not self.model.startswith(ANTHROPIC_MODELS_WITHOUT_EFFORT):
            request_kwargs["output_config"] = {"effort": settings.anthropic_effort}
        content = prompt
        if cached_prefix and prompt.startswith(cached_prefix) and prompt != cached_prefix:
            content = [
                {"type": "text", "text": cached_prefix, "cache_control": ANTHROPIC_CACHE},
                {"type": "text", "text": prompt[len(cached_prefix):]},
            ]
        message = self.anthropic_client.messages.create(
            model=self.model,
            max_tokens=max_tokens + ANTHROPIC_THINKING_ALLOWANCE,
            messages=[
                {"role": "user", "content": content}
            ],
            **request_kwargs,
        )

        usage = getattr(message, "usage", None)
        # Claude reports cached tokens next to input_tokens, not as a part of them
        cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        self._record_usage(
            (getattr(usage, "input_tokens", 0) or 0) + cache_read + cache_write,
            getattr(usage, "output_tokens", 0),
            cache_read,
        )

        # A reply can start with thinking blocks, and a refused or cut-off one
        # may hold no text at all.
        text = "".join(block.text for block in message.content if block.type == "text")
        if message.stop_reason == "refusal" or not text:
            raise UnusableReplyError(
                f"Claude returned no usable text (stop_reason: {message.stop_reason})"
            )
        return text

    def generate_json(
        self,
        prompt: str,
        system_prompt: str | None = None,
        temperature: float | None = None,
        cached_prefix: str | None = None,
    ) -> dict:
        """
        Generate JSON output from LLM.

        Args:
            prompt: User prompt (should request JSON output)
            system_prompt: System prompt
            temperature: Sampling temperature
            cached_prefix: See :meth:`generate`

        Returns:
            Parsed JSON as dictionary
        """
        json_mode = self.supports_json_mode()

        # Only append the instruction when the provider cannot enforce JSON
        # itself and the prompt does not already ask for it. The templates in
        # config/prompts already end with such a line, so appending
        # unconditionally sent the same instruction twice.
        json_prompt = prompt
        if not json_mode and not self._asks_for_json(prompt):
            json_prompt = f"{prompt}\n\nRespond ONLY with valid JSON, no additional text."

        response = self.generate(
            json_prompt, system_prompt, temperature, json_mode=json_mode,
            cached_prefix=cached_prefix,
        )

        # Callers index into the result, so a bare list or string is no answer
        # PostgreSQL stores no NUL, and one would fail the insert of a whole batch.
        parsed = self._parse_json_response((response or "").replace("\\u0000", ""))
        if isinstance(parsed, dict):
            return parsed

        logger.error("Failed to parse JSON from LLM response")
        raise ValueError("Could not parse valid JSON from LLM response")

    def supports_json_mode(self) -> bool:
        """Whether the active provider can constrain output to valid JSON."""
        return self.provider in {"openai", "ollama"}

    @staticmethod
    def _asks_for_json(prompt: str) -> bool:
        """Rough check for a prompt that already demands JSON-only output."""
        tail = prompt[-400:].lower()
        return "json" in tail and ("only" in tail or "no additional text" in tail)

    @staticmethod
    def _parse_json_response(response: str) -> dict | None:
        """Parse an LLM reply into a dict, repairing common damage.

        Returns None when nothing usable could be recovered.
        """
        if not response:
            return None

        try:
            return json.loads(response)
        except json.JSONDecodeError as e:
            logger.warning(f"Initial JSON parse failed: {e}. Attempting extraction...")

        # JSON wrapped in a markdown code fence
        fenced = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', response, re.DOTALL)
        if fenced:
            try:
                return json.loads(fenced.group(1))
            except json.JSONDecodeError:
                pass

        # Any brace-delimited object, with common damage repaired
        candidate = re.search(r'\{.*\}', response, re.DOTALL)
        if candidate:
            json_str = candidate.group(0)
            # Trailing commas before a closing brace/bracket
            json_str = re.sub(r',(\s*[}\]])', r'\1', json_str)
            # Missing comma between two quoted properties on separate lines
            json_str = re.sub(r'"\s*\n\s*"', '",\n"', json_str)
            try:
                return json.loads(json_str)
            except json.JSONDecodeError:
                pass

        return None

    def get_embedding(self, text: str) -> list[float]:
        """
        Get text embedding using configured provider.

        Args:
            text: Text to embed

        Returns:
            Embedding vector
        """
        return self.get_embedding_with_model(text)[0]

    def get_embedding_with_model(self, text: str) -> tuple[list[float], str]:
        """Embed one text; see :meth:`get_embeddings_with_model`."""
        embeddings, model = self.get_embeddings_with_model([text])
        return embeddings[0], model

    def get_embeddings_with_model(self, texts: list[str]) -> tuple[list[list[float]], str]:
        """Embed ``texts`` in one request and report which model was used.

        The two available models live in different vector spaces
        (text-embedding-3-small is 1536-dimensional, all-mpnet-base-v2 is
        768). Mixing them in one column makes similarity comparisons
        meaningless, so the model name travels with the vector and callers
        should persist it alongside.

        Returns:
            (one embedding vector per text, model name)
        """
        # Use OpenAI embeddings if available
        if self.provider == "openai" and hasattr(self, 'openai_client'):
            try:
                response = self.openai_client.embeddings.create(
                    model=OPENAI_EMBEDDING_MODEL,
                    input=[text[:8191] for text in texts]  # OpenAI has max input length
                )
                ordered = sorted(response.data, key=lambda item: item.index)
                return [item.embedding for item in ordered], OPENAI_EMBEDDING_MODEL
            except Exception as e:
                logger.warning(
                    "Failed to get embedding from OpenAI (%s). Falling back to %s, "
                    "which is a DIFFERENT vector space - these embeddings are not "
                    "comparable with previously stored OpenAI ones.",
                    e,
                    LOCAL_EMBEDDING_MODEL,
                )

        # Fallback: use sentence-transformers on CPU
        try:
            model = _get_local_embedding_model()
            embeddings = model.encode(texts, convert_to_numpy=True, device=LOCAL_EMBEDDING_DEVICE)
            return embeddings.tolist(), LOCAL_EMBEDDING_MODEL
        except ImportError:
            raise  # optional package, left out of the Docker image
        except Exception as e:
            logger.error(f"Failed to generate embedding: {e}")
            raise

    def count_tokens(self, text: str) -> int:
        """
        Estimate token count (rough approximation).

        Args:
            text: Text to count tokens for

        Returns:
            Approximate token count
        """
        # Rough approximation: ~4 characters per token
        return len(text) // CHARS_PER_TOKEN


def shared_prefix(template: str) -> str:
    """The instructions of a prompt template, which are the same for every article."""
    return template.partition("{title}")[0].format()


class ProviderDownError(RuntimeError):
    """Not attempted, because the calls before it already failed at the provider."""


def is_provider_failure(exc: BaseException) -> bool:
    """Whether a call failed for a reason that the next article will share.

    A rejected request (400) or an unusable reply concerns one article only.
    """
    status = _http_status(exc)
    if status is not None:
        # 404: the configured model does not exist (any more)
        return status in {401, 403, 404} or _is_worth_retrying(exc)
    return isinstance(exc, (ConnectionError, TimeoutError, requests.RequestException)) or (
        type(exc).__name__ in {"APIConnectionError", "APITimeoutError"}
    )


def map_llm_calls(
    call: Callable, items: Iterable, concurrency: int, first_alone: bool = False
) -> list:
    """Run ``call`` for every item with up to ``concurrency`` in flight.

    Results keep the order of ``items``. A failed call yields its exception
    instead of a result, so one bad article cannot lose the whole batch.
    ``call`` runs on worker threads and must not use a database session.

    ``first_alone`` finishes the first call before the others start. A cached
    prompt prefix is readable only after the call that wrote it, so calls that
    start together would all pay for writing it.

    Once MAX_PROVIDER_FAILURES calls failed at the provider and none succeeded,
    the rest is not attempted. Each would wait for its timeouts and retries.
    """
    lock = Lock()
    failures = successes = 0

    def attempt(item):
        nonlocal failures, successes
        if not successes and failures >= MAX_PROVIDER_FAILURES:
            return ProviderDownError("the provider is not answering")
        try:
            result = call(item)
        except Exception as exc:
            with lock:
                failures += is_provider_failure(exc)
            return exc
        with lock:
            successes += 1
        return result

    items = list(items)
    workers = min(concurrency, len(items))
    if workers <= 1:
        return [attempt(item) for item in items]
    done = [attempt(items.pop(0))] if first_alone else []
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="llm") as pool:
        return done + list(pool.map(attempt, items))


def truncate_for_prompt(text: str, max_tokens: int) -> str:
    """Trim ``text`` to roughly ``max_tokens`` tokens, on a word boundary.

    Callers used to slice by a hard-coded character count, which cut mid-word
    and gave no indication of the actual budget being spent.
    """
    if not text:
        return ""

    max_chars = max_tokens * CHARS_PER_TOKEN
    if len(text) <= max_chars:
        return text

    clipped = text[:max_chars]
    # Prefer the last sentence end, then the last space, so the model is not
    # handed a fragment of a word.
    for boundary in ('. ', '\n', ' '):
        cut = clipped.rfind(boundary)
        if cut > max_chars * 0.6:
            return clipped[:cut + len(boundary)].rstrip()
    return clipped


_llm_service: LLMService | None = None
_llm_service_lock = Lock()


def get_llm_service() -> LLMService:
    """Return the shared LLM service, constructing it on first use.

    Deliberately lazy, for the same reason ``src.utils.cache`` is: building
    this at import time meant that merely importing an agent constructed an
    HTTP client, and on the Ollama provider issued a probe request that blocks
    for up to OLLAMA_PROBE_TIMEOUT seconds when no server is running. That
    cost was paid by every process that touched an agent module, including
    test collection and the GUI.
    """
    global _llm_service

    if _llm_service is None:
        with _llm_service_lock:
            if _llm_service is None:
                _llm_service = LLMService()

    return _llm_service


class _LazyLLMServiceProxy:
    """Module-level ``llm_service`` name that resolves on first attribute access."""

    def __getattr__(self, name):
        return getattr(get_llm_service(), name)

    def __setattr__(self, name, value):
        setattr(get_llm_service(), name, value)


# Global LLM service instance
llm_service = _LazyLLMServiceProxy()
