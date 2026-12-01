# Python Standard Library Dependencies
import datetime
import json
import os

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The run log: one line in Output/run_log.jsonl for every time a collection session starts
# or ends on this computer, and for every restart the supervisor makes. It answers "was the
# collector running, and if not, when did it stop and why", which the per-session folders
# cannot: a session that dies leaves only a folder that stops.
#
# Read it with pandas.read_json(path, lines=True).

FILE_NAME = "run_log.jsonl"


def record(output_dir, event, **fields):
    # Appends one event and makes sure it is on disk before returning. Returns the line written.
    line = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "event": event}
    line.update(fields)
    os.makedirs(output_dir, exist_ok=True)
    with open(os.path.join(output_dir, FILE_NAME), "a", encoding="utf-8") as file:
        file.write(json.dumps(line, ensure_ascii=False) + "\n")
        file.flush()
        os.fsync(file.fileno())
    return line


def read(output_dir):
    path = os.path.join(output_dir, FILE_NAME)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


# Test code below
if __name__ == '__main__':
    pass # Replace this with function calls or test code
