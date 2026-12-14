# GitPilot backend (FastAPI)

See the top-level [README.md](../README.md) (architecture, API, security) and [RUN_GUIDE.md](../RUN_GUIDE.md) (setup).

Quick reference (from `backend/`, virtualenv active, database running):

```bash
pip install -r requirements.txt            # app dependencies
cp .env.example .env                       # then fill in SECRET_KEY, TOKEN_ENCRYPTION_KEY, GitHub + OpenAI
alembic upgrade head                       # create schema + enable pgvector
uvicorn app.main:app --reload --port 8000  # run (single process)

pip install -r requirements-dev.txt        # + test dependencies
python -m pytest tests -q                  # tests use the `gitpilot_test` database
```
Tests use `TEST_DATABASE_URL` (default `postgresql://gitpilot:gitpilot@localhost:5432/gitpilot_test`);
they run the real migrations on that database and TRUNCATE its tables between tests — never point it at data you care about.

New migration after changing models: `alembic revision --autogenerate -m "describe change"`, review it, `alembic upgrade head`.
