import os
import sys
import json
import uuid
import base64
from datetime import datetime
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.backends import default_backend
import snowflake.connector


def get_private_key():
    private_key_raw = os.environ['SNOWFLAKE_PRIVATE_KEY_RAW']
    if not private_key_raw.startswith('-----'):
        private_key_raw = base64.b64decode(private_key_raw).decode('utf-8')
    p_key = serialization.load_pem_private_key(
        private_key_raw.encode(), password=None, backend=default_backend()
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


def generate_sql(cursor, database, schema, question):
    prompt = (
        f"You are a SQL expert. Generate ONLY a SQL query (no explanation, "
        f"no markdown, no backticks) to answer this question.\n"
        f"Table: {database}.{schema}.AR_INVOICES\n"
        f"Columns: INVOICE_ID (VARCHAR), INVOICE_DATE (DATE), "
        f"CUSTOMER_NAME (VARCHAR), BUSINESS_UNIT (VARCHAR), "
        f"INVOICE_AMOUNT_USD (NUMBER), PAYMENT_STATUS (VARCHAR - PAID/PENDING/OVERDUE), "
        f"DAYS_OUTSTANDING (NUMBER)\n"
        f"Question: {question}"
    )
    prompt_escaped = prompt.replace("'", "''")
    sql = (
        f"SELECT AI_COMPLETE('claude-sonnet-4-6', "
        f"'{prompt_escaped}', "
        f"OBJECT_CONSTRUCT('max_tokens', 200, 'temperature', 0))"
    )
    cursor.execute(sql)
    generated = cursor.fetchone()[0].strip()
    if generated.startswith('```'):
        lines = generated.split('\n')
        generated = '\n'.join(lines[1:-1] if lines[-1].startswith('```') else lines[1:])
    return generated.strip().rstrip(';')


def execute_sql(cursor, sql):
    try:
        cursor.execute(sql)
        rows = cursor.fetchall()
        if rows and len(rows) > 0:
            return rows[0][0], None
        return None, "No rows returned"
    except Exception as e:
        return None, str(e)


def check_result(actual, expected_check):
    if actual is None:
        return False, "No result returned"
    try:
        actual_num = float(actual)
    except (TypeError, ValueError):
        return False, f"Cannot convert '{actual}' to number"

    expected_val = expected_check["value"]
    if expected_check["type"] == "exact_value":
        ok = abs(actual_num - expected_val) < 0.01
        return ok, f"Expected {expected_val}, got {actual_num}"
    elif expected_check["type"] == "approx_value":
        tol = expected_check.get("tolerance", 1.0)
        ok = abs(actual_num - expected_val) <= tol
        return ok, f"Expected ~{expected_val} (±{tol}), got {actual_num}"
    return False, f"Unknown check type"


def write_results_to_snowflake(cursor, run_id, environment, build_id,
                                semantic_view, total, passed, failed,
                                score, threshold, verdict, results):
    details_json = json.dumps(results)
    sql = """
        INSERT INTO CICD_DEMO_DB.ANALYTICS.EVAL_RUNS
        (RUN_ID, RUN_TIMESTAMP, ENVIRONMENT, BUILD_ID, SEMANTIC_VIEW_NAME,
         TOTAL_QUESTIONS, PASSED, FAILED, SCORE_PCT, THRESHOLD, VERDICT, DETAILS)
        SELECT %s, CURRENT_TIMESTAMP(), %s, %s, %s, %s, %s, %s, %s, %s, %s,
               PARSE_JSON(%s)
    """
    cursor.execute(sql, (run_id, environment, build_id, semantic_view,
                         total, passed, failed, score, threshold, verdict,
                         details_json))
    print(f"Results written to CICD_DEMO_DB.ANALYTICS.EVAL_RUNS (run_id={run_id})")


def run_evaluation(conn, database, schema, semantic_view, dataset_path, threshold,
                   environment, build_id):
    with open(dataset_path, 'r') as f:
        dataset = json.load(f)

    total = len(dataset)
    passed = 0
    results = []
    cursor = conn.cursor()

    print(f"\n{'='*60}")
    print(f"EVALUATION: {database}.{schema}.{semantic_view}")
    print(f"Environment: {environment} | Build: {build_id}")
    print(f"Dataset: {dataset_path} ({total} questions)")
    print(f"Pass threshold: {threshold}%")
    print(f"{'='*60}\n")

    for i, test_case in enumerate(dataset):
        question = test_case["question"]
        print(f"[{i+1}/{total}] {question}")

        generated_sql = generate_sql(cursor, database, schema, question)
        print(f"  SQL: {generated_sql[:100]}...")

        sql_keywords = test_case.get("expected_sql_contains", [])
        sql_upper = generated_sql.upper()
        missing_kw = [kw for kw in sql_keywords if kw.upper() not in sql_upper]

        actual, error = execute_sql(cursor, generated_sql)
        if error:
            print(f"  FAIL (SQL error): {error[:80]}")
            results.append({"question": question, "generated_sql": generated_sql,
                           "passed": False, "detail": f"SQL error: {error[:200]}"})
            continue

        result_ok, msg = check_result(actual, test_case["expected_result_check"])
        if result_ok:
            passed += 1
            print(f"  PASS: {msg}")
        else:
            print(f"  FAIL: {msg}")

        results.append({"question": question, "generated_sql": generated_sql,
                       "passed": result_ok, "detail": msg,
                       "missing_keywords": missing_kw})
        print()

    failed = total - passed
    score = (passed / total) * 100 if total > 0 else 0
    verdict = "PASS" if score >= threshold else "FAIL"

    print(f"{'='*60}")
    print(f"SCORE: {passed}/{total} ({score:.1f}%)")
    print(f"THRESHOLD: {threshold}%")
    print(f"VERDICT: {verdict}")
    print(f"{'='*60}")

    run_id = str(uuid.uuid4())[:8]
    write_results_to_snowflake(cursor, run_id, environment, build_id,
                                semantic_view, total, passed, failed,
                                score, threshold, verdict, results)
    cursor.close()
    return verdict == "PASS", score


def main():
    database = os.environ['SF_DATABASE']
    schema = os.environ['SF_SCHEMA']
    semantic_view = os.environ.get('SF_SEMANTIC_VIEW', 'AR_INVOICE_ANALYSIS')
    dataset_path = os.environ.get('EVAL_DATASET', 'evaluations/eval_dataset.json')
    threshold = float(os.environ.get('EVAL_THRESHOLD', '80'))
    environment = os.environ.get('EVAL_ENVIRONMENT', schema)
    build_id = os.environ.get('BUILD_BUILDID', 'local')

    conn = get_connection()
    print(f"Connected. Running evaluation against {database}.{schema}.{semantic_view}")

    passed, score = run_evaluation(conn, database, schema, semantic_view,
                                    dataset_path, threshold, environment, build_id)
    conn.close()

    if not passed:
        print(f"\nEVALUATION FAILED: Score {score:.1f}% below threshold {threshold}%")
        sys.exit(1)
    else:
        print(f"\nEVALUATION PASSED: Score {score:.1f}% meets threshold {threshold}%")


if __name__ == '__main__':
    main()
