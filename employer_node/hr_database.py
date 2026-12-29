"""
hr_database.py — reads from an employer's own HR database (one file per company).
"""
import config
from shared.database import fetch_all


def employer_database_path(company_code: str):
    return config.EMPLOYER_DIR / f"{company_code}.db"


def relieved_employees(company_code: str) -> list:
    """Every employee who has left and therefore has an AuthentiQ ID, in staff-number order."""
    return fetch_all(employer_database_path(company_code),
                     "SELECT * FROM employees WHERE authentiq_id IS NOT NULL ORDER BY employee_id")
