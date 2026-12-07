d = {"a": 10, "b": 20, "c": 30}
d["b"] = d["b"] * 2
del d["a"]
print(list(d.keys()))
