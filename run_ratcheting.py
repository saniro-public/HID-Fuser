import os

os.environ["HIDFUSER_RATCHETING"] = "1"

from hidfuser.__main__ import safe_main

if __name__ == "__main__":
    safe_main()
