import os
import sys
import glob
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.backends import default_backend
import snowflake.connector


def get_private_key():
    private_key_raw = os.environ['SNOWFLAKE_PRIVATE_KEY_RAW']
    # Azure DevOps may strip newlines from secret variables — restore them
    if '-----BEGIN' in private_key_raw and '\n' not in private_key_raw:
        private_key_raw = private_key_raw.replace(' ', '\n')
        private_key_raw = private_key_raw.replace('-----BEGIN\nPRIVATE\nKEY-----', '-----BEGIN PRIVATE KEY-----')
        private_key_raw = private_key_raw.replace('-----END\nPRIVATE\nKEY-----', '-----END PRIVATE KEY-----')
    p_key = serialization.load_pem_private_key(
        private_key_raw.encode(),
        password=None,
        backend=default_backend()
    )
    return p_key.private_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption()
    )


def get_connection():
    return snowflake.connector.connect(
        account=os.environ['SNOWFLAKE_ACCOUNT'],
        user=os.environ['SNOWFLAKE_USER'],
        private_key=get_private_key(),
        warehouse=os.environ['SF_WAREHOUSE'],
        role=os.environ['SF_ROLE']
    )


def deploy_semantic_views(conn, database, schema):
    for yaml_file in sorted(glob.glob('semantic-views/*.yaml')):
        print(f"Deploying semantic view: {yaml_file}")
        with open(yaml_file, 'r') as f:
            yaml_content = f.read()

        yaml_content = yaml_content.replace('${DATABASE}', database)
        yaml_content = yaml_content.replace('${SCHEMA}', schema)

        sql = f"""CALL SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML(
            '{database}.{schema}',
            $${yaml_content}$$
        );"""

        cursor = conn.cursor()
        cursor.execute(sql)
        result = cursor.fetchone()
        print(f"  Result: {result[0]}")
        cursor.close()


def deploy_agents(conn, database, schema, build_id='local'):
    for yaml_file in sorted(glob.glob('agents/*.yaml')):
        agent_name = os.path.basename(yaml_file).replace('.yaml', '').upper()
        print(f"Deploying agent: {agent_name}")

        with open(yaml_file, 'r') as f:
            spec = f.read()

        spec = spec.replace('${DATABASE}', database)
        spec = spec.replace('${SCHEMA}', schema)

        sql = f"""CREATE OR REPLACE AGENT {database}.{schema}.{agent_name}
            COMMENT = 'Deployed via CI/CD - Build {build_id}'
            FROM SPECIFICATION
            $${spec}$$;"""

        cursor = conn.cursor()
        cursor.execute(sql)
        result = cursor.fetchone()
        print(f"  Result: {result[0]}")
        cursor.close()


def main():
    database = os.environ['SF_DATABASE']
    schema = os.environ['SF_SCHEMA']
    build_id = os.environ.get('BUILD_BUILDID', 'local')

    conn = get_connection()
    print(f"Connected. Deploying to {database}.{schema}")

    deploy_semantic_views(conn, database, schema)
    deploy_agents(conn, database, schema, build_id)

    conn.close()
    print("Deployment complete.")


if __name__ == '__main__':
    main()
