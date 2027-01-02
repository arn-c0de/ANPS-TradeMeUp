# PostgreSQL backups on Windows

Run `pg_backup.ps1` with Windows PowerShell or PowerShell 7. Install matching PostgreSQL client tools and add them to `PATH`, or set `PG_BIN` to their folder.

## Create a backup

```powershell
.\pg_backup.ps1 -Host localhost -DbName trademeup -User trademeup_user -Compress
```

By default, PostgreSQL can use its password file (`%APPDATA%\postgresql\pgpass.conf` on Windows) or prompt in an interactive console. For unattended runs, use that password file or supply `PGPASSWORD` securely to the process and pass `-UseEnvPassword`. Schedule the script with `powershell -NoProfile -File` followed by the script path and arguments.

- `-Host` (alias for `-DbHost`), `-Port`, `-DbName` and `-User` select the connection. The database name may contain letters, digits, underscores, dots, spaces and hyphens, and must start with a letter, digit or underscore.
- `-OutDir` selects the backup directory. The default is `backups` in the current directory. On Windows, the destination must support Windows access control lists. Use a directory whose contents only authorized accounts can modify.
- `-Format custom` is the default. The script reads the complete archive with `pg_restore` before publishing. `-Format plain` produces a SQL dump and checks that `pg_dump` succeeded and wrote data.
- `-Compress` publishes a ZIP after checking that its contents match the original dump.
- `-RetentionDays` defaults to 30. After a successful backup, the script removes only expired files matching this tool's backup names for the selected database. Set it to 0 to keep all backups.

Use the documented PostgreSQL restore procedure with a trusted archive. If compressed, extract the ZIP first. For plain SQL the restore script requires `--allow-plain-sql`. See [the security guide](../SECURITY.md) for staging and cutover behavior.
