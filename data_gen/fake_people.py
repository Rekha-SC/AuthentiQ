"""
fake_people.py — small helpers that make realistic but FAKE Indian data.

Nothing here is a real person. Each function makes one kind of value
(a name, a PAN, a phone number...) in the correct real-world FORMAT,
so the rest of the system behaves as it would with real data.

Faker:
    The design doc uses the Faker library (Indian locale) for names.
    If Faker is installed (`pip install faker`) we use it; if not, we fall
    back to the built-in name lists below, so this step runs with plain Python.
"""
import hashlib
import hmac
import random
import string
from datetime import date, timedelta

try:
    from faker import Faker
    faker_generator = Faker("en_IN")
    faker_generator.seed_instance(42)   # seed Faker too, so names repeat on every run
except ImportError:                     # Faker not installed -> use our own lists
    faker_generator = None

UPPERCASE_LETTERS = string.ascii_uppercase
DIGITS = string.digits
ID_CHARACTERS = UPPERCASE_LETTERS + DIGITS

FIRST_NAMES = [
    "Aarav", "Vivaan", "Aditya", "Arjun", "Rohan", "Karthik", "Suresh", "Rahul", "Vikram", "Manoj",
    "Priya", "Ananya", "Divya", "Lakshmi", "Meera", "Kavya", "Sneha", "Pooja", "Deepa", "Nandini",
    "Rajesh", "Ganesh", "Harish", "Naveen", "Sanjay", "Anjali", "Swathi", "Revathi", "Shruti", "Nisha",
]
LAST_NAMES = [
    "Sharma", "Iyer", "Reddy", "Nair", "Patel", "Gupta", "Menon", "Rao", "Kumar", "Pillai",
    "Singh", "Joshi", "Krishnan", "Subramanian", "Das", "Bhat", "Verma", "Naidu", "Shetty", "Agarwal",
]

# Department -> list of (designation, (minimum CTC, maximum CTC) in lakhs per annum)
DESIGNATIONS_BY_DEPARTMENT = {
    "Engineering": [("Software Engineer", (4, 8)), ("Senior Software Engineer", (8, 16)),
                    ("Tech Lead", (15, 28)), ("Engineering Manager", (25, 45))],
    "Quality":     [("QA Engineer", (3.5, 7)), ("Senior QA Engineer", (7, 13))],
    "Data":        [("Data Analyst", (4, 9)), ("Data Scientist", (9, 22))],
    "HR":          [("HR Executive", (3, 6)), ("HR Manager", (8, 18))],
    "Finance":     [("Accountant", (3, 6)), ("Finance Manager", (10, 22))],
    "Sales":       [("Sales Executive", (3, 6)), ("Sales Manager", (8, 18))],
}

# Exit status -> how often it happens (weights add up to 1.0)
EXIT_STATUS_WEIGHTS = {"Resigned": 0.85, "Contract completed": 0.08, "Terminated": 0.07}


def person_name(random_generator: random.Random) -> tuple[str, str]:
    """Return (first_name, last_name)."""
    if faker_generator:
        return faker_generator.first_name(), faker_generator.last_name()
    return random_generator.choice(FIRST_NAMES), random_generator.choice(LAST_NAMES)


def make_pan(random_generator: random.Random, name: str, holder_type: str = "P") -> str:
    """
    PAN format: 5 letters + 4 digits + 1 letter, e.g. KMNPS1234K
      - letters 1-3: random
      - letter 4: holder type, 'P' = Person, 'C' = Company
      - letter 5: first letter of the surname (or company name)
      - 4 digits, then a final check letter
    """
    random_letters = "".join(random_generator.choices(UPPERCASE_LETTERS, k=3))
    random_digits = "".join(random_generator.choices(DIGITS, k=4))
    check_letter = random_generator.choice(UPPERCASE_LETTERS)
    return f"{random_letters}{holder_type}{name[0].upper()}{random_digits}{check_letter}"


def hash_pan(pan: str, secret_key: bytes) -> str:
    """HMAC-SHA256 of the PAN. Same PAN + same key -> always the same hash,
    so AuthentiQ can compare hashes without ever storing the PAN itself."""
    return hmac.new(secret_key, pan.upper().encode(), hashlib.sha256).hexdigest()


def make_phone(random_generator: random.Random) -> str:
    """Indian mobile: +91, then 10 digits starting with 6, 7, 8 or 9."""
    first_digit = random_generator.choice("6789")
    remaining_digits = "".join(random_generator.choices(DIGITS, k=9))
    return f"+91{first_digit}{remaining_digits}"


def make_email(first_name: str, last_name: str, random_generator: random.Random) -> str:
    """Personal email (the candidate keeps it after leaving the company)."""
    def letters_only(text: str) -> str:
        return "".join(character for character in text.lower() if character.isalpha())

    number_suffix = random_generator.randint(1, 999)
    return f"{letters_only(first_name)}.{letters_only(last_name)}{number_suffix}@example.com"


def random_date(random_generator: random.Random, start_date: date, end_date: date) -> date:
    """A random day between start_date and end_date (both included)."""
    days_between = (end_date - start_date).days
    return start_date + timedelta(days=random_generator.randint(0, days_between))


def pick_exit_status(random_generator: random.Random) -> str:
    statuses = list(EXIT_STATUS_WEIGHTS)
    weights = list(EXIT_STATUS_WEIGHTS.values())
    return random_generator.choices(statuses, weights=weights, k=1)[0]


def make_authentiq_id(random_generator: random.Random, company_code: str, issue_year: int) -> str:
    """
    AuthentiQ ID format from the design doc: AQ-ORB-2026-7F3K9D2A
      AQ    = AuthentiQ
      ORB   = issuing company code
      2026  = year the ID was issued (relieving year)
      last 8 = random letters/digits, so IDs cannot be guessed in sequence
    """
    random_part = "".join(random_generator.choices(ID_CHARACTERS, k=8))
    return f"AQ-{company_code}-{issue_year}-{random_part}"


def make_uan(random_generator: random.Random) -> str:
    """UAN (EPFO Universal Account Number): 12 digits, starting with 10."""
    return "10" + "".join(random_generator.choices(DIGITS, k=10))
