import psycopg2
from psycopg2 import pool
import json
import os

# Get absolute path to config.json
CONFIG_PATH = os.path.join(os.path.dirname(__file__), 'config.json')

def load_config():
    if not os.path.exists(CONFIG_PATH):
        # Provide a default structure if config.json is missing (common in Docker)
        return {"database": {}}
    with open(CONFIG_PATH, 'r') as f:
        return json.load(f)

# Allow override via environment variable for Hugging Face Spaces/Docker
env_db_url = os.environ.get('DATABASE_URL')
config = load_config()['database']

# Define connection pool
if env_db_url:
    # Prioritize environmental variable for Docker/HF Spaces
    connection_pool = psycopg2.pool.SimpleConnectionPool(
        1, 20,
        dsn=env_db_url
    )
elif config.get('host', '').startswith('postgresql://'):
    connection_pool = psycopg2.pool.SimpleConnectionPool(
        1, 20,
        dsn=config['host']
    )
else:
    connection_pool = psycopg2.pool.SimpleConnectionPool(
        1, 20,
        user=config.get('user'),
        password=config.get('password'),
        host=config.get('host'),
        port=config.get('port', 5432),
        database=config.get('dbname')
    )

def get_connection():
    return connection_pool.getconn()

def release_connection(conn, close=False):
    connection_pool.putconn(conn, close=close)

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
        release_connection(conn, close=True) # Discard the dead connection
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
        release_connection(conn, close=True) # Discard the dead connection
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
