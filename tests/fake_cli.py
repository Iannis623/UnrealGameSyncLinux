"""Test fixture only. Does not talk to Perforce or Unreal."""
import json
import os
import sys
import time

args = sys.argv[1:]
if "-Mj" in args:
    if os.environ.get("UGS_FAKE_FAIL"):
        print(json.dumps({"severity": 3, "data": "Session expired"}))
        sys.exit(1)
    for number, user, description in [
        (18429, "maya", "Improve world streaming transitions\nExample data for UI tests only."),
        (18421, "alex", "Update environment materials"),
        (18407, "sam", "Fix multiplayer reconnect handling"),
    ]:
        print(json.dumps({"change": str(number), "time": "1793786400", "user": user, "desc": description}))
elif args == ["-help"]:
    print("Fixture UGS help\n  status  Show workspace state\n  sync    Sync a change\n  build   Build project")
elif args == ["status"]:
    print("Fixture workspace status; this is not a live UGS workspace.")
elif args and args[0] == "slow":
    print("Working", flush=True)
    time.sleep(30)
else:
    print(json.dumps({"argv": args, "cwd": os.getcwd(), "client": os.environ.get("P4CLIENT", "")}))
