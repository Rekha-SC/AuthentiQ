"""
The AuthentiQ platform itself.

data_gen/  = the SIMULATED outside world (government registers, employers, candidates).
authentiq/ = OUR product. It may only reach the outside world the way the real
             product would: through a registry lookup, an employer API, an OTP.
Keeping the two apart means the platform code would work unchanged if the
simulated world were swapped for the real one.
"""
