# Choosing a range size per manager

On ctr01 the Confluent 4.0.4 hardwaremanagement plugins ipmi.py and redfish.py create one asyncio task per node in perform_requests and yield queued results. A single 100-node request can therefore trigger 100 node tasks. The exporter holds the connection until the stream ends and publishes a sensor batch after its paths finish. Larger ranges reduce calls while increasing exposure to a slow node. Internal task creation does not guarantee 100 simultaneous BMC transactions.

## Measurements

Three nodes per method, one range at a time. Mean elapsed milliseconds per three-node sensor sweep across two trials in reverse order. Each pair starts after 33 idle seconds. Repeat is immediate. Cache state is inferred from timing. No service restart or cache invalidation. These are experimental path combinations for power and inlet, independent of the production strategy names. The measurements predate conditional bulk inlet reuse. The current replay script runs only distributed scheduling.

| Plan | Paths under sensors/hardware | IPMI idle / repeat | Redfish idle / repeat |
|---|---|---:|---:|
| Targeted | normalized/total_power and normalized/inlet_temp | 10 / 6 | 4910 / 432 |
| Category | power/all and temperature/all | 127 / 130 | 5862 / 3805 |
| Full | all/all | 651 / 662 | 4471 / 1745 |
| Hybrid | all/all plus normalized power, normalized inlet if ambient missing or ambiguous | 701 / 648 | 5393 / 2088 |

[Paired results](strategies.csv) repeat the same range time for each node. Each non-targeted pair shares one subsequent normalized reference outside timing. Ambient Temp in Celsius matched 34/36 Redfish comparisons. Both differences were one degree. Sys Power matched normalized watts in 11/36 comparisons. Sampling times differ. Hybrid never needed inlet fallback. In [separate bracketing tests](inlet.csv), all 15 stable normalized pairs matched bulk and all three changes matched one endpoint. This supports using ambient as a candidate when already fetching bulk on these models. It cannot establish general equivalence across chassis, firmware or aggregation rules.

A distributed six-node check after 33 idle seconds returned IPMI sensors at 0.275 s, IPMI health at 0.458 s, Redfish health at 2.429 s and complete coverage at 6.515 s. With a single batch per collector and method, default phases now fit in one second. Explicit spread settings take priority.

## Timing replay

[All 448 simulations](replay.csv) use virtual time for 120 s, health every 60 s and sensors every 30 s. Both schedulers use the real pool admission logic. Simulated reads sleep for mean measured three-node path durations, including health from [earlier validation](live.csv). All batches use these durations regardless of size. No parsing cost, latency variation, errors, backend contention or cache evolution is modeled. The idle and repeat scenarios apply one timing profile throughout. Completions count node operations by cutoff. A blank first sweep means incomplete sensor coverage. The 50,000-node cases are theoretical only.

At 2,000 homogeneous nodes the targeted idle profile yields the following distributed results. Targets are 4,000 health and 8,000 sensor completions. Work in flight at cutoff affects totals.

| Method | Batch | Slots | Health | Sensors | First sensor sweep (s) |
|---|---:|---:|---:|---:|---:|
| IPMI | 100 | 1 | 4000 | 8000 | 29.26 |
| Redfish | 32 | 2 | 3984 | 768 | incomplete |
| Redfish | 100 | 1 | 3500 | 1700 | incomplete |
| Redfish | 100 | 2 | 4000 | 4000 | 59.52 |
| Redfish | 100 | 4 | 4000 | 7700 | 34.16 |

Redfish demand at 100 nodes per range is 20 * (4.91 / 30 + 0.958 / 60) = 3.59 occupied slots on average. Four leaves little margin. Test real ranges incrementally before changing defaults. Use a collective member's local node count for sizing.

## Reproduction

The first two commands issue live reads. Replace the placeholders with literal nodes in the same order. The last command runs offline with the recorded CSVs.

```sh
.venv/bin/python -m tools.compare_strategies ip1,ip2,ip3 rf1,rf2,rf3
.venv/bin/python -m tools.bracket_inlet rf1,rf2,rf3
.venv/bin/python -m tools.replay_strategies
```
