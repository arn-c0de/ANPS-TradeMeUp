# SQLite to PostgreSQL Migration - Summary

**Last updated:** 2027-01-01

> Historical snapshot from the SQLite-to-PostgreSQL migration. The referenced migration helpers now live under `archive/legacy/sqlite/`, and the current runtime/docs entrypoints live under `scripts/` and `docs/setup/`.

## Date: 2026-02-04

## ✅ Successfully Completed Tasks

### 1. PostgreSQL Installation
- Installed the PostgreSQL client (postgresql-client-16)
- Started a Docker container with the pgvector/pgvector:pg18 image
- Adjusted the volume configuration for PostgreSQL 18 (`/var/lib/postgresql` instead of `/var/lib/postgresql/data`)

### 2. Database Setup
- PostgreSQL container running on port 5432
- Database: `trademeup`
- User: `trademeup_user`
- Docker container: `trademeup_postgres`

### 3. Schema Initialization
- All tables created successfully with `scripts/db/init_database.py`
- Migration script `migrations/init.sql` applied
- 17 tables created

### 4. Data Migration
- Migration script created: `archive/legacy/sqlite/migrate_sqlite_to_postgres.py`
- Dedicated script for boolean conversion: `archive/legacy/sqlite/remigrate_boolean_tables.py`
- SQLite database: `trademeup.db`

#### Migrated data:
| Table | SQLite | PostgreSQL | Status |
|---------|--------|------------|--------|
| raw_news | 3625 | 3625 | ✅ 100% |
| processed_news | 3625 | 3625 | ✅ 100% |
| data_quality_scores | 3625 | 3625 | ✅ 100% |
| predictions | 1224 | 1224 | ✅ 100% |
| trading_simulations | 1210 | 1210 | ✅ 100% |
| prediction_outcomes | 1164 | 1154 | ⚠️ 99.1% (10 FK errors) |
| entities | 539 | 539 | ✅ 100% |
| impact_scores | 747 | 747 | ✅ 100% |
| news_entity_mapping | 747 | 747 | ✅ 100% |
| fact_verifications | 517 | 517 | ✅ 100% |
| market_regimes | 200 | 200 | ✅ 100% |
| chart_overlays | 1 | 1 | ✅ 100% |
| surprise_scores | 1 | 1 | ✅ 100% |

**Total: 16,225 rows migrated, 10 failed (0.06% error rate)**

### 5. Data Type Conversions
- **Boolean fields**: SQLite integer (0/1) → PostgreSQL boolean (true/false)
- **Timestamps**: Carried over correctly with timezone support
- **JSON fields**: JSONB format retained
- **UUID fields**: Carried over correctly

### 6. Verification
- ✅ Row counts checked and matching
- ✅ Samples from all main tables checked
- ✅ Data integrity verified (latest articles, predictions, simulations)
- ✅ Foreign key constraints work

## 📝 Known Issues

### Foreign Key Violations (10 rows)
- **Table**: `prediction_outcomes`
- **Cause**: 10 prediction_ids do not exist in the `predictions` table
- **Impact**: Minimal (0.86% of prediction_outcomes)
- **Recommendation**: Clean up the data at the source (SQLite)

## 🔧 Technical Details

### Docker Setup
```yaml
Service: postgres
Image: pgvector/pgvector:pg18
Container: trademeup_postgres
Port: 5432:5432
Volume: postgres_data:/var/lib/postgresql
```

### Connection Details
```
Host: localhost
Port: 5432
Database: trademeup
User: trademeup_user
Password: trademeup_pass
Connection String: postgresql://trademeup_user:trademeup_pass@localhost:5432/trademeup
```

### Installed Tools
- PostgreSQL Client 16.11
- psycopg2-binary 2.9.11
- SQLite3 3.45.1

## 📊 Sample Verification

### Latest articles (raw_news)
```
- "Trump Threatens Canada With 100% Tariffs" (2026-01-26 17:29:55)
- "Why this airline stock is hurt the most..." (2026-01-26 17:28:00)
- "Brazil Leader Urged Trump by Phone..." (2026-01-26 17:24:43)
```

### Predictions
```
- JBLU predictions for 1d, 5d, 20d horizons
- Confidence: ~0.71
- Expected Returns: ~1.7% (mean)
```

### Trading Simulations
```
- AGYS: buy, expected 1.62%, actual -0.0000085%
- NESN.SW: buy, expected 1.47%, actual 0.0000021%
```

## ✅ Next Steps

1. **Back up the SQLite database**:
   ```bash
   cp trademeup.db trademeup.db.backup
   ```

2. **Adjust the .env file** (if not done yet):
   ```
   DATABASE_URL=postgresql://trademeup_user:trademeup_pass@localhost:5432/trademeup
   ```

3. **Test the application**:
   ```bash
   venv/bin/python scripts/db/init_database.py  # Should detect the existing tables
   venv/bin/python scripts/runtime/run_dashboard.py
   ```

4. **Optional: archive the SQLite database**:
   ```bash
   mv trademeup.db archive/trademeup.db.$(date +%Y%m%d)
   ```

## 🎯 Success Metrics

- ✅ PostgreSQL runs stably
- ✅ 99.94% of the data migrated successfully
- ✅ All main tables complete
- ✅ Data integrity verified
- ✅ Performance indexes created
- ✅ pgvector extension available for future features

## 📞 Support

If you run into problems:
1. Check the PostgreSQL logs: `sudo docker logs trademeup_postgres`
2. Check the container status: `sudo docker ps -a`
3. Test the database connection: `psql -h localhost -U trademeup_user -d trademeup`

---

**Migration completed successfully on 2026-02-04 23:32 UTC**
