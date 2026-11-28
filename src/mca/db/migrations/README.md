# Migrations

The schema version is stored in the `kv` table under `schema_version`. `Repo.init()` creates version 1 through `metadata.create_all`, which is idempotent.

To change the schema:
1. Bump `SCHEMA_VERSION` in `db/schema.py`.
2. Add `vN_<name>.sql` here with the ALTER statements.
3. Apply it in `Repo.init()` when the stored version is lower.

On Postgres, switch to Alembic and point it at `mca.db.schema.metadata` as the target metadata.
