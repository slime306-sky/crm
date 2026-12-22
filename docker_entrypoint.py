"""Load a mounted .env file, then replace this process with the given command.

Variables already supplied by the deployment always win over the file.
"""

import os
import sys

from dotenv import dotenv_values

for name, value in dotenv_values(".env").items():
    os.environ.setdefault(name, value or "")

os.execvp(sys.argv[1], sys.argv[1:])
