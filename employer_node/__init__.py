"""
employer_node/ — the software that runs INSIDE each employer's own systems.

In the real product, AuthentiQ gives approved employers this "node" software.
It runs on the employer's servers, next to their HR database, and:
    - keeps the employer's private signing keys (never sent to AuthentiQ)
    - issues AuthentiQ records at relieving: hash every field, sign, store
    - prints the signed letters
    - (Step 5) answers AuthentiQ's read-only "does this match?" questions

So the three parts of the project are:
    data_gen/       the simulated outside world (registry, HR data, candidates)
    employer_node/  software at each employer
    authentiq/      the AuthentiQ platform
"""
