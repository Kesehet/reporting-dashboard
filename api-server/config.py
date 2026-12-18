import os
import json
import sys
from pathlib import Path



def read_env_to_json(env_path=".env"):
    env_dict = {}
    if not os.path.exists(env_path):
        return env_dict
    with open(env_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, value = line.split("=", 1)
                env_dict[key.strip()] = value.strip().strip('"').strip("'")
    return env_dict

def get_env_value(key, env_path=".env"):
    # A deliberately selected historical env file must be read independently.
    if env_path != ".env":
        return read_env_to_json(env_path).get(key, None)
    if key in os.environ:
        return os.environ[key]
    return read_env_to_json(env_path).get(key, None)


def load_runtime_environment():
    """Use the same deployed environment for API, CSV loader and cache warmer."""
    from dotenv import load_dotenv
    if getattr(sys, "frozen", False):
        load_dotenv(Path(sys.executable).resolve().parent / ".env", override=False)
    load_dotenv(Path.cwd() / ".env", override=False)

CONFIG = read_env_to_json()