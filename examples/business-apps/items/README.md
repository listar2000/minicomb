# The inputs

Each `scenario.json` is one line of `gen_scenario.jsonl` in the data set [Snowflake/AgentWorldModel-1K](https://huggingface.co/datasets/Snowflake/AgentWorldModel-1K), as it was on 2026-12-29 (commit `dde80a0`). The authors of Agent World Model made it with a language model. The only change is the line breaks of the JSON.

| Folder | `name` in the data set | The app |
| --- | --- | --- |
| `contracts` | `contract_lifecycle_management_1` | LegalDock, contracts and what they oblige to |
| `insurance-claims` | `insurance_claims_management_1` | ClaimWise, claims for homes and cars |
| `pharmacy` | `healthcare_pharmacy_management_1` | PharmaLane, a pharmacy's prescriptions and stock |
| `freight` | `logistics_management_4` | RouteGrid, shipments of a freight forwarder |

We chose these four by hand, because each is an office's daily work and its rules decide what is right. Shops, bookings and social networks, a large part of the data set, are not among them.

Copyright Snowflake, licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
