"""Apply additive migrations with an explicitly authorized maintenance credential."""
import os
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
from migrate_database import main

if __name__ == "__main__":
    main(dimensions=True)
