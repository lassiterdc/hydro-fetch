STEPS = {
    'fetch-day1': {'after': [], 'waits': [], 'cores': 1, 'repeats': 1, 'requests_radar': 2, 'mem_mb': 200, 'work': '{"call":"pkg.source:fetch","cores":1,"label":"day1","memory":200000000,"most_bytes":4000,"requests":2,"values":{"pattern":"{day}"}}'},
    'fetch-day2': {'after': [], 'waits': [], 'cores': 1, 'repeats': 0, 'requests_radar': 1, 'mem_mb': 200, 'work': '{"call":"pkg.source:fetch","cores":1,"label":"day2","memory":200000000,"most_bytes":5000,"requests":1,"values":{}}'},
    'make-rain-day1': {'after': ['endings/fetch-day1.json'], 'waits': [], 'cores': 1, 'repeats': 0, 'mem_mb': 1000, 'work': '{"call":"pkg.product:make","cores":1,"held":[],"label":"rain-day1","memory":1000000000,"products":[],"target":"/store/rain-day1","units":["day1"],"values":{"how":"mean"}}'},
    'make-rain-day2': {'after': ['endings/fetch-day1.json', 'endings/fetch-day2.json'], 'waits': [], 'cores': 2, 'repeats': 0, 'mem_mb': 1000, 'work': '{"call":"pkg.product:make","cores":2,"held":[{"digest":"0000000000000000000000000000000000000000000000000000000000000000","product":"/store/rain-day0","record":"/store/rain-day0.provenance.json"}],"label":"rain-day2","memory":1000000000,"products":["/store/rain-day0"],"target":"/store/rain-day2","units":["day1","day2"],"values":{}}'},
    'make-total-day2': {'after': ['endings/make-rain-day2.json'], 'waits': [], 'cores': 1, 'repeats': 0, 'mem_mb': 1000, 'work': '{"call":"pkg.product:make","cores":1,"held":[],"label":"total-day2","memory":1000000000,"products":["/store/rain-day2"],"target":"/store/total-day2","units":[],"values":{}}'},
    'delete-day1': {'after': ['endings/fetch-day1.json', 'endings/make-rain-day1.json', 'endings/make-rain-day2.json'], 'waits': [], 'cores': 1, 'repeats': 0, 'work': '{"call":"pkg.source:delete","label":"day1","values":{"pattern":"{day}"}}'},
    'delete-day2': {'after': ['endings/fetch-day2.json', 'endings/make-rain-day2.json'], 'waits': [], 'cores': 1, 'repeats': 0, 'work': '{"call":"pkg.source:delete","label":"day2","values":{}}'},
}

rule all:
    input:
        [f"endings/{name}.json" for name in STEPS],

rule fetch:
    input:
        after=lambda wildcards: STEPS["fetch-" + wildcards.name]["after"],
        waits=lambda wildcards: STEPS["fetch-" + wildcards.name]["waits"],
    output:
        "endings/fetch-{name}.json",
    params:
        work=lambda wildcards: STEPS["fetch-" + wildcards.name]["work"],
    threads: lambda wildcards: STEPS["fetch-" + wildcards.name]["cores"]
    resources:
        mem_mb=lambda wildcards: STEPS["fetch-" + wildcards.name].get("mem_mb", 0),
        requests_radar=lambda wildcards: STEPS["fetch-" + wildcards.name].get("requests_radar", 0),
        tries_left=lambda wildcards, attempt: STEPS["fetch-" + wildcards.name]["repeats"] + 1 - attempt,
    retries: 1
    shell:
        "exec python -m hydro_fetch.orchestration.steps fetch --ending {output}"
        " --after {input.after} --waits {input.waits} --work {params.work:q}"
        " --tries-left {resources.tries_left}"

rule make:
    input:
        after=lambda wildcards: STEPS["make-" + wildcards.name]["after"],
        waits=lambda wildcards: STEPS["make-" + wildcards.name]["waits"],
    output:
        "endings/make-{name}.json",
    params:
        work=lambda wildcards: STEPS["make-" + wildcards.name]["work"],
    threads: lambda wildcards: STEPS["make-" + wildcards.name]["cores"]
    resources:
        mem_mb=lambda wildcards: STEPS["make-" + wildcards.name].get("mem_mb", 0),
        tries_left=lambda wildcards, attempt: STEPS["make-" + wildcards.name]["repeats"] + 1 - attempt,
    retries: 0
    shell:
        "exec python -m hydro_fetch.orchestration.steps make --ending {output}"
        " --after {input.after} --waits {input.waits} --work {params.work:q}"
        " --tries-left {resources.tries_left}"

rule delete:
    input:
        after=lambda wildcards: STEPS["delete-" + wildcards.name]["after"],
        waits=lambda wildcards: STEPS["delete-" + wildcards.name]["waits"],
    output:
        "endings/delete-{name}.json",
    localrule: True
    params:
        work=lambda wildcards: STEPS["delete-" + wildcards.name]["work"],
    threads: lambda wildcards: STEPS["delete-" + wildcards.name]["cores"]
    resources:
        tries_left=lambda wildcards, attempt: STEPS["delete-" + wildcards.name]["repeats"] + 1 - attempt,
    retries: 0
    shell:
        "exec python -m hydro_fetch.orchestration.steps delete --ending {output}"
        " --after {input.after} --waits {input.waits} --work {params.work:q}"
        " --tries-left {resources.tries_left}"
