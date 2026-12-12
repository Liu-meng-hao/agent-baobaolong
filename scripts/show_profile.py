import json

d = json.load(open("var/profile.json", encoding="utf-8"))

print(f"pack        : {d['pack']}")
print(f"data_version: {d['data_version']}")
print(f"data_time   : {d['data_time']}")
print(f"health      : {d['health']['score']} ({d['health']['passed']}/{d['health']['total']})")

print("\njoins:")
for j in d["joins"]:
    print(
        f"  {j['left']:>14s} -> {j['right']:14s}"
        f"  {j['match_rate']:6.1%}  expect_ok={j.get('expect_ok')}"
    )

print("\nadvice:")
for a in d["advice"]:
    print(f"  - {a}")

print("\nhealth checks:")
for c in d["health"]["checks"]:
    print(f"  [{'OK' if c['ok'] else '!!'}] {c['name']}: {c['detail']}")