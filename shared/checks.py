"""
checks.py — the PASS / FAIL report every check_*.py script uses.

    report = CheckReport()
    report.section("Keys")
    report.check("Zyntriq has no key", fakeco_key is None)
    report.finish()          # prints "27/28 checks passed." and exits with code 1 if any failed

The exit code matters: 0 = all passed, 1 = something failed. Automated tools
(and a future CI pipeline on GitHub) read that code to know if a build is good.
"""


class CheckReport:
    def __init__(self):
        self.results: list[bool] = []

    @staticmethod
    def section(title: str) -> None:
        print(title)

    def check(self, description: str, passed: bool) -> bool:
        passed = bool(passed)
        self.results.append(passed)
        print(f"  [{'PASS' if passed else 'FAIL'}] {description}")
        return passed

    def finish(self) -> None:
        print(f"\n{sum(self.results)}/{len(self.results)} checks passed.")
        raise SystemExit(0 if all(self.results) else 1)
