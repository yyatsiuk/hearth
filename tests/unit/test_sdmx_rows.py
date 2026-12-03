"""SDMX-JSON data messages read as one labelled row per observation."""

import json
from datetime import UTC, datetime

from hearth.answers.data.reply import render_data


def _values(*names: str) -> list[dict[str, str]]:
    return [{"id": name[:3].upper(), "name": name} for name in names]


# Version 1.0, series keys: the shape of the OECD's format=jsondata reply.
_SERIES = {
    "meta": {"id": "EXAMPLE"},
    "data": {
        "dataSets": [
            {
                "action": "Information",
                "series": {
                    "0:0:0": {"attributes": [0], "observations": {"0": [1338.8, 0], "1": [1340.1]}},
                    "1:0:0": {
                        "attributes": [0],
                        "observations": {"0": [2228.3, 0], "1": [2226, 1]},
                    },
                    "2:0:0": {"attributes": [0], "observations": {"0": [1872, 0]}},
                },
            }
        ],
        "structure": {
            "name": "Average annual hours worked",
            "dimensions": {
                "series": [
                    {
                        "id": "REF_AREA",
                        "name": "Reference area",
                        "values": _values("Germany", "Mexico", "Korea"),
                    },
                    {"id": "MEASURE", "name": "Measure", "values": _values("Hours worked")},
                    {
                        "id": "UNIT_MEASURE",
                        "name": "Unit of measure",
                        "values": _values("Hours per year per person"),
                    },
                ],
                "observation": [
                    {
                        "id": "TIME_PERIOD",
                        "name": "Time period",
                        "roles": ["TIME_PERIOD"],
                        "values": [{"id": "2023", "name": "2023"}, {"id": "2024", "name": "2024"}],
                    },
                ],
            },
            "attributes": {
                "series": [{"id": "DECIMALS", "name": "Decimals", "values": _values("One")}],
                "observation": [
                    {
                        "id": "OBS_STATUS",
                        "name": "Observation status",
                        "values": _values("Normal value", "Provisional"),
                    },
                ],
            },
        },
    },
}

# Version 2.x, flat keys holding every dimension, a data-set level dimension and a list of
# structures that each data set names by position.
_FLAT = {
    "data": {
        "structures": [
            {
                "name": "Exchange rates",
                "dimensions": {
                    "dataSet": [{"id": "FREQ", "name": "Frequency", "values": _values("Monthly")}],
                    "series": [],
                    "observation": [
                        {"id": "CURRENCY", "name": "Currency", "values": _values("Yen", "Krone")},
                        {
                            "id": "TIME_PERIOD",
                            "name": "Time period",
                            "values": [{"value": "2024-01"}, {"value": "2024-02"}],
                        },
                    ],
                },
                "measures": {"observation": [{"id": "OBS_VALUE", "name": "Rate"}]},
                "attributes": {
                    "observation": [
                        {
                            "id": "UNIT_MULT",
                            "name": "Unit multiplier",
                            "values": _values("Units", "Hundreds"),
                        }
                    ],
                },
            }
        ],
        "dataSets": [
            {
                "structure": 0,
                "observations": {
                    "0:0": [157.4, 0],
                    "0:1": [158.9, 0],
                    "1:0": [11.52, 1],
                    "1:1": [11.61, 1],
                },
            }
        ],
    }
}


def _reply(message: object, query: str | None = None, offset: int | None = None) -> str:
    text = json.dumps(message)
    reply = render_data(text, "json", query, 30_000, datetime.now(UTC), offset)
    assert reply is not None
    return "\n".join((reply.label, reply.body, reply.footer))


def test_series_keys_become_labelled_rows_with_the_constant_labels_said_once() -> None:
    text = _reply(_SERIES)
    assert "SDMX observations, one row each" in text and "1 object" not in text
    assert "Same in every row: Measure: Hours worked; Decimals: One." in text
    assert "| Reference area | Time period | Value | Unit of measure | Observation status |" in text
    assert "| Germany | 2023 | 1338.8 | Hours per year per person | Normal value |" in text
    # An observation without its optional attribute leaves that cell empty.
    assert "| Germany | 2024 | 1340.1 | Hours per year per person |  |" in text
    assert "| Mexico | 2024 | 2226 | Hours per year per person | Provisional |" in text
    assert "Rows 1-5 of 5" in text


def test_a_query_selects_rows_by_label_and_period() -> None:
    text = _reply(_SERIES, "Korea Mexico Germany 2023 hours")
    assert "Rows: 3 matched" in text
    for value in ("1338.8", "2228.3", "1872"):
        assert value in text
    assert "1340.1" not in text and "2226" not in text
    korea = _reply(_SERIES, "Korea")
    assert "| Korea | 2023 | 1872 |" in korea and "Germany" not in korea


def test_flat_observation_keys_and_a_list_of_structures() -> None:
    text = _reply(_FLAT)
    assert "Exchange rates" in text and "Frequency: Monthly" in text
    assert "| Currency | Time period | Rate | Unit multiplier |" in text
    assert "| Krone | 2024-02 | 11.61 | Hundreds |" in text
    assert "| Yen | 2024-01 | 157.4 | Units |" in text
    assert "| Krone | 2024-01 | 11.52 |" in _reply(_FLAT, "Krone 2024-01")


def test_offset_pages_the_rows() -> None:
    text = _reply(_SERIES, offset=3)
    assert "Rows 4-5 of 5" in text and "Germany" not in text and "| Mexico | 2024 |" in text


def test_a_path_query_still_reads_the_source_value() -> None:
    reply = render_data(
        json.dumps(_SERIES), "json", "$.data.structure.name", 30_000, datetime.now(UTC)
    )
    assert reply is not None and "Average annual hours worked" in reply.body
    assert "SDMX" not in reply.label


def test_a_document_that_only_resembles_sdmx_keeps_its_ordinary_reply() -> None:
    resembling = [
        # Keys that are not positions.
        {
            "data": {
                "dataSets": [{"series": {"DEU:2023": {"observations": {"0": [1]}}}}],
                "structure": _SERIES["data"]["structure"],
            }
        },
        # A position past the dimension's values.
        {
            "data": {
                "dataSets": [{"series": {"7:0:0": {"observations": {"0": [1]}}}}],
                "structure": _SERIES["data"]["structure"],
            }
        },
        # Data sets without a structure that names their dimensions.
        {"dataSets": [{"series": {"0": {"observations": {"0": [1]}}}}], "structure": {"id": "x"}},
    ]
    for message in resembling:
        reply = render_data(json.dumps(message), "json", None, 30_000, datetime.now(UTC))
        assert reply is None or "SDMX" not in reply.label
