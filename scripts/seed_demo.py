"""Facility seed entry point for a running local environment.
PMS slot seeding is executed independently per facility by scripts/start.ps1.
This script seeds only the Parking Network from the operator configuration.
"""
from seed_network import main
if __name__=='__main__':main()
