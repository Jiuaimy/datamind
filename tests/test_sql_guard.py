"""SQLGlot 静态安全护栏单元测试（离线可运行）"""

import unittest

from app.core.sql_guard import SQLSecurityError, validate_and_sanitize_sql


class TestSQLGuard(unittest.TestCase):
    def test_valid_join_auto_limit(self):
        sql = (
            "SELECT r.region_name, SUM(f.order_amount) AS total_sales "
            "FROM fact_order f JOIN dim_region r ON f.region_id = r.region_id "
            "GROUP BY r.region_name"
        )
        res = validate_and_sanitize_sql(sql)
        self.assertTrue(res.limit_applied)
        self.assertIn("LIMIT 500", res.sql.upper())
        self.assertEqual(set(res.tables), {"fact_order", "dim_region"})

    def test_strip_markdown_fences_and_clamp_limit(self):
        sql = "```sql\nSELECT * FROM fact_order LIMIT 99999\n```"
        res = validate_and_sanitize_sql(sql, max_rows=200)
        self.assertTrue(res.limit_applied)
        self.assertIn("LIMIT 200", res.sql.upper())

    def test_cte_allowed_without_false_positive(self):
        sql = (
            "WITH regional AS ("
            "SELECT region_id, SUM(order_amount) AS amt FROM fact_order GROUP BY region_id"
            ") SELECT d.region_name, regional.amt "
            "FROM regional JOIN dim_region d ON regional.region_id = d.region_id"
        )
        res = validate_and_sanitize_sql(sql)
        self.assertEqual(set(res.tables), {"fact_order", "dim_region"})

    def test_reject_dml_and_ddl(self):
        cases = [
            "DROP TABLE fact_order",
            "DELETE FROM fact_order WHERE order_id = '1'",
            "UPDATE fact_order SET order_amount = 0",
            "INSERT INTO dim_region VALUES ('R999','a','b','c')",
            "TRUNCATE TABLE fact_order",
            "ALTER TABLE fact_order ADD COLUMN x INT",
        ]
        for sql in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(SQLSecurityError):
                    validate_and_sanitize_sql(sql)

    def test_reject_stacked_queries(self):
        with self.assertRaises(SQLSecurityError):
            validate_and_sanitize_sql("SELECT * FROM fact_order; DROP TABLE fact_order")

    def test_reject_dangerous_functions(self):
        cases = [
            "SELECT SLEEP(10) FROM fact_order",
            "SELECT BENCHMARK(1000000, MD5('a'))",
            "SELECT LOAD_FILE('/etc/passwd')",
        ]
        for sql in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(SQLSecurityError):
                    validate_and_sanitize_sql(sql)

    def test_reject_system_schemas_and_unknown_tables(self):
        cases = [
            "SELECT * FROM information_schema.tables",
            "SELECT * FROM mysql.user",
            "SELECT * FROM meta.table_info",
            "SELECT * FROM secret_payroll",
        ]
        for sql in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(SQLSecurityError):
                    validate_and_sanitize_sql(sql)


if __name__ == "__main__":
    unittest.main()
