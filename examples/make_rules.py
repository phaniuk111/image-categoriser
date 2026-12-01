"""Write examples/rules.xlsx, an example rules sheet: python examples/make_rules.py"""
from pathlib import Path

import pandas as pd

REG = "registry.example.com"
RULES = [  # label, query, category. Order matters: with "first" match mode the earliest matching row wins.
    ("Ingress controller", f'Registry == "{REG}" & Repository.str.contains("mirror/ingress-nginx")', "Platform"),
    ("Monitoring", f'Registry == "{REG}" & (Artefact == "prometheus" | Artefact == "grafana")', "Platform"),
    ("Databases", 'Artefact.str.contains("postgres") | Artefact.str.contains("redis")', "Databases"),
    ("Team apps", f'Registry == "{REG}" & Repository.str.startswith("apps/")', "Applications"),
    ("Docker Hub", 'Registry == "docker.io"', "Third party"),        # catch-all, so it goes last
]

if __name__ == "__main__":
    out = Path(__file__).with_name("rules.xlsx")
    pd.DataFrame(RULES, columns=["label", "query", "category"]).to_excel(out, sheet_name="Categories", index=False)
    print("wrote", out)
