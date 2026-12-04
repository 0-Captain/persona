"""Observe the focused unit batch's initial host launch on its owned simulator."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

import apple_launch_diagnostics as launch
import apple_regular_visual_watch as visual

# Export only symbol and image tokens in sampled call-graph frames. Raw sample
# headers, paths, arguments, addresses, log messages and stderr stay private.
FRAME = re.compile(r"^\s*[*+|:!\s]*\d+\s+([_A-Za-z][_A-Za-z0-9:$.<>-]{0,159})\s+\(in ([\w.-]{1,80})\)")
SERVICES = ("testmanagerd", "SpringBoard", "runningboardd")
EVENT_WORDS = re.compile(r"\b(launch|launching|launched|suspend|suspended|resume|resumed|"
                         r"denied|failed|timeout|exited|terminated|foreground|assertion|acquire)\b", re.I)


def command_result(operation, *args):
    try:
        return {"status": "completed", "data": operation(*args)}
    except (TimeoutError, subprocess.TimeoutExpired):
        return {"status": "timeout"}
    except launch.OutputLimitError:
        return {"status": "output-limit"}
    except launch.StreamParseError:
        return {"status": "invalid-ndjson"}
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        code = re.search(r"\(exit (-?\d+)\)$", str(error))
        return {"status": "command-failure", "exit": int(code[1]) if code else None,
                "errno": getattr(error, "errno", None)}


def host_stack(udid, key, identity, debuggers, identities):
    def current():
        return visual.current_identity(udid, subprocess.run, debuggers, identities, key, identity)

    if not current():
        return {"status": "identity-changed"}
    command = ["sample", str(key[0]), "1", "-file", "/dev/stdout"]
    result = command_result(launch.bounded_output, command, 8, 512 * 1024)
    if result["status"] != "completed":
        return result
    block = result["data"].decode(errors="replace").partition("Call graph:\n")[2].split("\n\n", 1)[0]
    frames = [m.groups() for line in block.splitlines() if (m := FRAME.match(line))]
    if not current():
        return {"status": "identity-changed"}
    return {"status": "captured" if frames else "no-projectable-frames", "frames": frames[:24]}


def events(udid, bundle, start, end):
    predicate = "(" + " OR ".join(f'process == "{p}"' for p in SERVICES) + ")"
    predicate += f' AND (eventMessage CONTAINS "{bundle}" OR eventMessage CONTAINS[c] "{udid}")'
    command = ["xcrun", "simctl", "spawn", udid, "log", "show", "--style", "ndjson",
               "--info", "--debug", "--last", "1m", "--predicate", predicate]
    result = command_result(launch.stream_output, command, start, end, udid, bundle, 8)
    if result["status"] == "completed":
        entries = result.pop("data")
        result["matched"] = len(entries)
        result["events"] = [{"time": e["timestamp"], "process": e["process"],
                             "terms": sorted(set(EVENT_WORDS.findall(e["eventMessage"].lower())))}
                            for e in entries[:32]]
    return result


def tests_started(log):
    if not log.is_file():
        return False
    with log.open("rb") as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - 16384))
        return any(line.startswith((b"Test Suite '", b"Test Case '", "◇ Test run".encode()))
                   for line in f.read().splitlines())


def observe(root, destination, udid, bundle):
    launch.identity(udid, bundle)
    if launch.read_scope_file(root / "simulator.log").strip() != udid:
        raise launch.ScopeOwnedSimulatorError()
    destination.mkdir(parents=True, exist_ok=True)
    parent = os.getppid()
    start = datetime.now(timezone.utc)
    deadline = time.monotonic() + 600
    next_log = time.monotonic() + 45
    debuggers, identities = {}, {}
    samples = 0
    index = 0
    reason = "launch observation deadline"
    try:
        while time.monotonic() < deadline:
            if os.getppid() != parent:
                reason = "observer parent exited"
                break
            if tests_started(root / "ios-unit.log"):
                reason = "test execution observed"
                break
            now = datetime.now(timezone.utc)
            snapshot = visual.scoped_processes(udid, owned_debuggers=debuggers, process_identities=identities)
            path = destination / f"snapshot-{index:03}.json"
            snapshot.update(utc=now.isoformat(), udid=udid, bundle=bundle)
            launch.publish(path, json.dumps(snapshot))
            hosts = [p for p in snapshot["processes"] if p["name"] == "Persona"]
            if hosts and samples < 3:
                key = (hosts[0]["pid"], "Persona")
                snapshot["stack_pid"] = key[0]
                snapshot["stack"] = host_stack(udid, key, identities[key], debuggers, identities)
                samples += 1
            if time.monotonic() >= next_log:
                snapshot["simulator_log_show"] = events(udid, bundle, max(start, now - timedelta(minutes=1)), now)
                next_log = time.monotonic() + 45
            launch.publish(path, json.dumps(snapshot))
            index += 1
            time.sleep(10)
    except KeyboardInterrupt:
        reason = "batch ended"
    finally:
        launch.publish(destination / "observer.status.txt", reason + "\n")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    observe(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4])
