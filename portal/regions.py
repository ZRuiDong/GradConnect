import json
from pathlib import Path


OVERSEAS = "境外"
# Province and city names from AreaCity-JsSpider-StatsGov's 2025.251231.260403 release.
CITIES_BY_PROVINCE = json.loads(Path(__file__).with_name("regions.json").read_text(encoding="utf-8"))
CITIES_BY_PROVINCE[OVERSEAS] = [OVERSEAS]
