# The same data on several computers

Several computers can share one TradeMeUp database, for example a desktop and a laptop. Only one is active at a time. The
others do not run TradeMeUp, so nothing is collected, analysed or paid for twice.

The data goes through a Git repository of your own. **It contains the portfolio unencrypted**, so use a private
repository on a server you trust. `setup` refuses GitHub.

## Set up

On the computer that has the data, while TradeMeUp is running:

```bash
python3 scripts/sync.py setup desktop --remote ssh://git@SERVER/USER/trademeup-data.git   # without sudo
./run.sh sync push
```

GitLab creates a missing project at the first push, as a private one. On each other computer, which needs Docker, Git and
an SSH key for the repository:

```bash
# copy .env from the first computer by hand; it is never in Git
python3 scripts/sync.py setup laptop --remote ssh://git@SERVER/USER/trademeup-data.git
```

## Use

| Command | What happens |
|---|---|
| `./run.sh start` | Refused while another computer is active. Otherwise this one becomes active and loads the newest data |
| `./run.sh stop` | Saves the data and lets another computer continue |
| `./run.sh restart` | This computer stays active |
| `./run.sh sync status` | Which computer is active, and when it last saved |
| `./run.sh sync push` | Saves now |
| `./run.sh sync takeover` | Starts here although another computer is active, for example after a crash |
| `SYNC=off ./run.sh start` | Starts without the repository. What you do then is replaced at the next normal start |

If the pipeline ran when the other computer stopped or last saved, it continues after the start here. A paused one stays
paused. The desktop icon shows which computer is active and can save or take over, and the top bar of the dashboard
shows the last save, in red if there is a problem.

While TradeMeUp runs, a container saves the database every hour, and a systemd timer of your user uploads the file.
The backtest database is larger and is saved by `stop` and `sync push` only.

## What can go wrong

- **Before data is replaced**, the previous database of the computer goes to `backups/`.
- **The computer was offline at the stop:** it stays active, and the timer uploads the data later. Keep it on until
  `sync status` no longer shows it as active.
- **Another computer took over while this one still ran:** within about ten minutes, this one notices it, pauses its
  pipeline and uploads nothing. Stop it. What it had not saved is only in its own database.
- **The containers start again after a reboot** without `run.sh`. The timer checks them once you are logged in.
- **The database is suddenly much smaller**, less than a quarter of the last dump: it is not uploaded, and the computer
  stays active. If that is right: `./run.sh sync push --force`.
- **The other computer has a newer version:** the start is refused before anything changes. Run `git pull`.

The repository keeps the last three dumps and the last one of each of seven days, on the branch `state`. To use an old
one: `git show state:live-DATE.backup > old.backup`.
