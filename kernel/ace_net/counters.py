# SPDX-License-Identifier: Apache-2.0
import json
import subprocess
import sys


def query(*args):
    data = json.loads(subprocess.check_output(["bpftool", "-j", *args]))
    if isinstance(data, list):
        data, = data
    return data


def counts(program_id):
    prog = query("prog", "show", "id", program_id)
    if prog["name"] != "ace_egress" or prog["type"] != "sched_cls":
        raise ValueError("foreign tc program")
    map_id, = prog["map_ids"]
    if query("map", "show", "id", str(map_id))["name"] != "ace_dscp":
        raise ValueError("unexpected map")
    result = {}
    for key, label in enumerate(("latency", "bulk")):
        octets = [str(b) for b in key.to_bytes(4, sys.byteorder)]
        value = query("map", "lookup", "id", str(map_id), "key", *octets)["value"]
        if isinstance(value, list):
            value = int.from_bytes(bytes(int(x, 0) if isinstance(x, str) else x for x in value),
                                   sys.byteorder)
        result[label] = int(value)
    return result


if __name__ == "__main__":
    print(json.dumps(counts(sys.argv[1])))
