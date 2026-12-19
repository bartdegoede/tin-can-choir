"""Records bus CLI calls made by the offline provider (stands in for choir.cli)."""
import json
import os
import sys

with open(os.environ["FAKE_BUS_LOG"], "a") as fh:
    fh.write(json.dumps(dict(argv=sys.argv[1:], agent=os.environ.get("CHOIR_AGENT"),
                             turn=os.environ.get("CHOIR_TURN"),
                             home=os.environ.get("CHOIR_HOME"))) + "\n")
sys.exit(int(os.environ.get("FAKE_BUS_EXIT", "0")))
