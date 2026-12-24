# Live validation on ctr01

Six servers running through Confluent 4.0.4, three per method. The benchmark uses the exporter pool on the local socket. It requests normalized total power, normalized inlet temperature and hardware health in that order. Each path covers all three nodes before the next starts. No inventory or raw sensor dumps. The three-node configuration has only one range per path, so a second slot would be unused.

Each case starts with a fresh pool after 33 seconds without benchmark traffic, then immediately repeats the sequence on the same pool. A second pass reverses the case order. Idle allows the default 30-second Redfish response cache to expire. Other clients may refresh entries. Cache hits were not instrumented. IPMI sensor definitions can persist. The Redfish EnvironmentMetrics read uses a one-second cache, so even the repeat sequence can miss it. No caches were flushed.

## Elapsed milliseconds for three nodes

The two idle columns show individual trials. Repeat is the two-trial mean. Each total sums all three paths, excluding waits between trials. See [per-path results](live.csv) for all readings and timings.

| Method | Batch | Slots | Idle 1 | Idle 2 | Repeat |
|---|---:|---:|---:|---:|---:|
| ipmi | 1 | 1 | 818.2 | 830.4 | 864.6 |
| ipmi | 1 | 2 | 437.1 | 483.9 | 441.9 |
| ipmi | 2 | 1 | 692.8 | 725.3 | 687.1 |
| ipmi | 2 | 2 | 561.4 | 485.9 | 485.4 |
| ipmi | 3 | 1 | 522.5 | 488.7 | 481.0 |
| redfish | 1 | 1 | 9818.9 | 8998.8 | 2114.7 |
| redfish | 1 | 2 | 5959.7 | 5844.6 | 439.4 |
| redfish | 2 | 1 | 8348.8 | 7819.7 | 1721.1 |
| redfish | 2 | 2 | 5916.3 | 5775.2 | 1271.4 |
| redfish | 3 | 1 | 8514.5 | 5866.6 | 437.3 |

All 360 node-path checks passed. For this six-node group, start with three nodes per batch and one slot per method under a global cap of two. This minimizes request count and leaves room for both methods. If optimizing isolated method latency, test IPMI 1/2 and Redfish 2/2. With only two trials and three nodes per method these results do not establish fleet defaults. Avoid using repeat timings to size 30-second polling.

Run on a Confluent manager with six distinct, verified node names in the appropriate method lists. This makes live read requests for about seven minutes. The tool stops on errors, incomplete coverage or a path above ten seconds.

```sh
.venv/bin/python -m tools.live_validation ip1,ip2,ip3 rf1,rf2,rf3 > results.csv
```

## Mixed scheduler check

A separate 65-second distributed run used all six nodes, batch size three, two global slots and no method overrides. Sensors ran every 30 seconds and health every 60. All 12 node-collector records were successful and complete. Seven batches finished with no missed deadlines, retries, timeouts or connection errors. Mean scheduler lag was 0.83 ms. Total pool queue time was 0.282 ms for 12 requests including discovery. One connection served the run. The Python check process used 0.127 CPU seconds over the window and peaked at 29 MiB RSS. This excludes Confluent daemon resources.

After the scheduler stopped, three paired Redfish inlet checks with two seconds before each pair took 3883/431, 1285/285 and 1369/279 ms. All returned three readings. Immediate repeats still took hundreds of milliseconds. The measurement cannot establish which individual chassis responses were cached.
