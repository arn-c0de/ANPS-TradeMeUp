#!/bin/sh
# Trains the prediction models and scores finished predictions.
# ./run.sh runs this inside the gui container after every start.
#   --force   train again even if the models are recent
set -u

MODEL_MAX_AGE_DAYS=30

cd "$(dirname "$0")/../.."
exec 9>/tmp/trademeup-maintain.lock
if ! flock -n 9; then
    echo "Maintenance is already running."
    exit 0
fi

status=0
model="${MODEL_PATH:-./models}/xgboost_v1.0"
recent=$(find "${model}_1d.ubj" "${model}_5d.ubj" "${model}_20d.ubj" \
    -mtime "-$MODEL_MAX_AGE_DAYS" 2>/dev/null | wc -l)
if [ "${1:-}" != "--force" ] && [ "$recent" -eq 3 ]; then
    echo "Models are less than $MODEL_MAX_AGE_DAYS days old, not training."
else
    python scripts/train_prediction_model.py --only-if-useful || status=1
fi

python scripts/backfill_prediction_performance.py || status=1

if [ "$status" -eq 0 ]; then
    echo "Maintenance finished."
else
    echo "Maintenance finished with errors, see above."
fi
exit "$status"
