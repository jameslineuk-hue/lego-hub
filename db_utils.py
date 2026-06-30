import psycopg2
from psycopg2 import pool
import json
import os

# Get absolute path to config.json
CONFIG_PATH = os.path.join(os.path.dirname(__file__), 'config.json')

_connection_pool = None


def load_config():
    if not os.path.exists(CONFIG_PATH):
        # Provide a default structure if config.json is missing (common in Docker)
        return {"database": {}}
    with open(CONFIG_PATH, 'r') as f:
        return json.load(f)


def _create_connection_pool():
    env_db_url = os.environ.get('DATABASE_URL')
    config = load_config().get('database', {})

    if env_db_url:
        return psycopg2.pool.SimpleConnectionPool(1, 20, dsn=env_db_url)
    if config.get('host', '').startswith('postgresql://'):
        return psycopg2.pool.SimpleConnectionPool(1, 20, dsn=config['host'])
    if config.get('host') and config.get('dbname'):
        return psycopg2.pool.SimpleConnectionPool(
            1, 20,
            user=config.get('user'),
            password=config.get('password'),
            host=config.get('host'),
            port=config.get('port', 5432),
            database=config.get('dbname')
        )
    raise RuntimeError(
        "Database not configured. Set DATABASE_URL or provide database settings in config.json."
    )


def _get_pool():
    global _connection_pool
    if _connection_pool is None:
        _connection_pool = _create_connection_pool()
    return _connection_pool


def get_connection():
    return _get_pool().getconn()


def release_connection(conn, close=False):
    _get_pool().putconn(conn, close=close)


def query_db(query, args=(), one=False, retry=True):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(query, args)
            rv = cur.fetchall()
            column_names = [desc[0] for desc in cur.description]
            results = [dict(zip(column_names, row)) for row in rv]
            return (results[0] if results else None) if one else results
    except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
        release_connection(conn, close=True)  # Discard the dead connection
        if retry:
            print(f"Connection lost, retrying... ({e})")
            return query_db(query, args, one, retry=False)
        raise
    except Exception as e:
        print(f"Database query error: {e}")
        raise
    finally:
        if not conn.closed:
            release_connection(conn)


def execute_db(query, args=(), retry=True):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(query, args)
            conn.commit()
            return True
    except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
        release_connection(conn, close=True)  # Discard the dead connection
        if retry:
            print(f"Connection lost during execute, retrying... ({e})")
            return execute_db(query, args, retry=False)
        return False
    except Exception as e:
        print(f"Database error: {e}")
        conn.rollback()
        return False
    finally:
        if not conn.closed:
            release_connection(conn)


def init_db():
    # Only ensure schema exists; tables are pre-populated with reference data
    execute_db("CREATE SCHEMA IF NOT EXISTS dev;")


if __name__ == "__main__":
    init_db()
    print("Database initialized.")
