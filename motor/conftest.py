"""pytest setup for the motor folder: the tests always see the shipped settings, never this machine's own
motor.local.toml (an empty FROGGY_LOCAL_CONFIG turns the local file off; child processes inherit it)."""
import os

os.environ["FROGGY_LOCAL_CONFIG"] = ""
