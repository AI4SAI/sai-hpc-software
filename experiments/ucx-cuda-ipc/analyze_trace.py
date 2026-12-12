#!/usr/bin/env python3
"""Summarize legacy CUDA IPC import failures from one run's ipc-*.log files.

Each file describes one process, in sequence order. An export may be followed
by its exported_range line. The next open of the same handle in the same
context is the retry. Only successful closes before that retry count.
Reports use process and event numbers, never addresses, handles or paths.
"""
import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re

EVENT = re.compile(
    r"(\d+) (open|close|export) result=(\d+) address=(0x[\da-fA-F]+) "
    r"context=(\S+) device=(-?\d+) (?:caller=.*? )?handle=([\da-fA-F]*)"
)
RANGE = re.compile(r"  exported_range base=(0x[\da-fA-F]+) size=(\d+) buffer_id=(\d+)")


@dataclass(frozen=True)
class Event:
    sequence: int
    operation: str
    result: int
    address: int
    context: str
    device: int
    handle: str

    @property
    def scope(self):
        return self.context, self.device


@dataclass(frozen=True)
class Allocation:
    source: tuple
    base: int
    end: int
    buffer_id: int


def read_events(path, process, exports, owners):
    events = []
    pending = None
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            line = line.rstrip("\r\n")
            match = EVENT.fullmatch(line)
            if match:
                seq, op, result, addr, context, device, handle = match.groups()
                event = Event(int(seq), op, int(result), int(addr, 16), context, int(device), handle.lower())
                if events and event.sequence <= events[-1].sequence:
                    raise ValueError(f"process {process}, line {number}: unordered sequence")
                if not handle and (op == "open" or (op == "export" and not event.result)):
                    raise ValueError(f"process {process}, line {number}: missing handle")
                events.append(event)
                pending = event if op == "export" and not event.result else None
                if pending:
                    source = (process, *pending.scope)
                    if owners.setdefault(pending.handle, source) != source:
                        # Even an exporter without a range makes attribution ambiguous.
                        exports[pending.handle] = None
            elif line.lstrip().startswith("exported_range"):
                span = RANGE.fullmatch(line)
                if not span or pending is None:
                    raise ValueError(f"process {process}, line {number}: unexpected export range")
                start, size, ident = span.groups()
                base = int(start, 16)
                end = base + int(size)
                key = pending.handle
                if base <= pending.address < end and pending.device >= 0:
                    allocation = Allocation((process, *pending.scope), base, end, int(ident))
                    # Multiple exporters or reused handles make attribution ambiguous.
                    exports[key] = allocation if exports.get(key, allocation) == allocation else None
                else:
                    exports[key] = None
                pending = None
            elif line[:1].isdigit():
                raise ValueError(f"process {process}, line {number}: malformed event")
            else:
                # Stack frames and library mappings are unrelated to range ownership.
                pending = None
    return events


def compare_ranges(exports, incoming, retired):
    new = exports.get(incoming)
    old = exports.get(retired)
    if not new or not old or new.source != old.source:
        return {"overlap": None}
    return {
        "overlap": max(new.base, old.base) < min(new.end, old.end),
        "starts_below": new.base < old.base,
        "different_buffer": new.buffer_id != old.buffer_id if new.buffer_id and old.buffer_id else None,
        "different_handle": incoming != retired,
    }


def analyze_process(events, process, exports):
    active = {}
    pending = {}
    failures = []
    for event in events:
        address = event.scope, event.address
        key = event.scope, event.handle
        if event.operation == "close" and event.result == 0:
            previous = active.pop(address, None)
            if previous is None:
                continue
            for (scope, handle), failure in pending.items():
                if scope == event.scope and previous.sequence < failure["sequence"]:
                    failure["closed"].append(compare_ranges(exports, handle, previous.handle))
        elif event.operation == "open":
            failure = pending.pop(key, None)
            if failure is not None:
                failure.update(retry_sequence=event.sequence, recovered=not event.result)
            if event.result == 0:
                active[address] = event
            else:
                failure = dict(
                    process=process, sequence=event.sequence, result=event.result,
                    same_handle_already_open=any(
                        opened.scope == event.scope and opened.handle == event.handle
                        for opened in active.values()
                    ),
                    retry_sequence=None, recovered=False, closed=[],
                )
                pending[key] = failure
                failures.append(failure)
    return failures


def analyze(directory):
    exports = {}
    owners = {}
    traces = [read_events(path, index, exports, owners)
              for index, path in enumerate(sorted(directory.glob("ipc-*.log")), 1)]
    counts = Counter(event.operation for events in traces for event in events)
    if not counts["open"]:
        raise ValueError("no IPC open events in ipc-*.log files")
    failures = [failure for index, events in enumerate(traces, 1)
                for failure in analyze_process(events, index, exports)]
    return dict(files=len(traces), opens=counts["open"], failures=len(failures),
                all_recovered=bool(failures) and all(row["recovered"] for row in failures),
                same_handle_reimports=sum(row["same_handle_already_open"] for row in failures),
                trace=failures)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(analyze(args.directory), indent=2))
    except (OSError, ValueError) as error:
        parser.error(str(error))
