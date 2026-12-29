"""
registry.py — builds the MOCK GOVERNMENT REGISTRY (Step 2 of the data plan).

In real life, AuthentiQ would check a new issuer against:
    MCA   (Ministry of Corporate Affairs) -> company registration, CIN number
    GST   (Goods and Services Tax)         -> GSTIN number
    EPFO  (Employees' Provident Fund)      -> PF establishment code
    Udyam (MSME registration)              -> Udyam number, for very small firms

We can't call those government systems in a POC, so we build one small table
per register (named after the register, e.g. table "mca" with column "cin").
At onboarding, AuthentiQ looks up the numbers a company submits and gives it
trust Level A / B / C, or rejects it.

We also write issuer_applications.json: the numbers each company TYPES INTO
the onboarding form. Zyntriq submits numbers that look valid but are not in
any registry — that is exactly what our onboarding check must catch.
"""
import json
import random

import config
from data_gen.fake_people import ID_CHARACTERS, make_pan
from shared.database import open_database


def make_application(random_generator, company) -> dict:
    """The onboarding form a company fills in, with every number in the correct format."""
    incorporation_year = random_generator.randint(2005, 2018)
    company_pan = make_pan(random_generator, company["name"], holder_type="C")
    return {
        "company_code": company["code"],
        "company_name": company["name"],
        # CIN e.g. U72200KA2015PTC123456 (72200 = IT services, KA = Karnataka)
        "cin": f"U72200KA{incorporation_year}PTC{random_generator.randint(100000, 999999)}",
        # GSTIN = state code 29 (Karnataka) + company PAN + entity number + 'Z' + check character
        "gstin": f"29{company_pan}1Z{random_generator.choice(ID_CHARACTERS)}",
        "pf_code": f"KNBNG{random_generator.randint(1000000, 9999999)}",            # EPFO establishment code
        "udyam_no": f"UDYAM-KA-03-{random_generator.randint(1000000, 9999999)}",   # MSME registration
    }


def build_registry(random_generator: random.Random) -> list[dict]:
    """Create gov_registry.db and return each company's onboarding application."""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.REGISTRY_DB.unlink(missing_ok=True)          # start fresh on every run

    applications = []
    with open_database(config.REGISTRY_DB) as connection:
        for registry_name, number_field in config.REGISTRY_NUMBER_FIELDS.items():
            connection.execute(f"CREATE TABLE {registry_name} "
                               f"({number_field} TEXT PRIMARY KEY, company_name TEXT NOT NULL, status TEXT NOT NULL)")

        for company in config.COMPANIES:
            application = make_application(random_generator, company)
            for registry_name, number_field in config.REGISTRY_NUMBER_FIELDS.items():
                if company["registry"][registry_name]:
                    # Real registration: the number goes into the government table.
                    connection.execute(f"INSERT INTO {registry_name} VALUES (?, ?, 'Active')",
                                       (application[number_field], company["name"]))
                elif not company["submits_fake_numbers"]:
                    application[number_field] = None   # honest company without this registration leaves it empty
                # A fake company keeps its invented number, which no table contains.
            applications.append(application)

    config.APPLICATIONS_FILE.write_text(json.dumps(applications, indent=2))
    return applications
