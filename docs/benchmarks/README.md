# Validation and benchmarks

Live tests on Confluent 4.0.4 covered six nodes, mixed sensor collection, health polling and exclusion of unassigned nodes. Reassignment and timeouts were simulated. Multi-manager failover and live fleet capacity remain unverified.

## Scheduler comparison on ctr01

The original comparison and commands below refer to commit ed5b76c. Current tools run distributed scheduling only. The basic benchmark now defaults to 100 nodes per batch, two slots and up to 2,000 nodes.

Run from the checkout with the exporter dependencies installed on Linux.

```sh
.venv/bin/python tools/benchmark_schedulers.py
.venv/bin/python tools/benchmark_schedulers.py --slots 2
.venv/bin/python tools/benchmark_schedulers.py --nodes 1000 --seconds 60 --real
```

The first two runs use virtual time for 120 seconds. The third uses wall time. All use the exporter with in-memory discovery and responses, 32 nodes per batch, one IPMI power path every 30 seconds and hardware health every 60 seconds. Each hardware request takes 50 ms in the model. Pool pacing is disabled. Virtual time excludes CPU cost. Real network, cache, BMC and Redfish performance remain unmeasured by this test.

Peak counts node operations started in the busiest aligned second. A health read and power read for one node count twice. Busy seconds count buckets with starts. Completion counts reflect fake responses before cutoff.

| Nodes | Cycle peak, 8 slots | Distributed peak, 8 slots |
|---:|---:|---:|
| 1,000 | 2,000 | 96 |
| 5,000 | 5,120 | 288 |
| 10,000 | 5,120 | 512 |
| 50,000 | 5,120 | 2,528 |

At 50,000 nodes both started all 300,000 operations. Distributed starts filled 120 seconds versus 60 for cycle. Distributed had 96 operations outstanding at cutoff. The wall-time check reproduced both 1,000-node peaks.

The required average is 1,563 batches times (1/30 + 1/60), or 78.15 requests per second. Two slots at 50 ms provide at most 40. Both peaked at 1,280 node operations per second. Distributed started 99,984 health and 53,584 power operations. Cycle started 100,000 and 50,000. Allow headroom for extra sensor paths, metadata and slow responses.

## Tuning

The package uses distributed scheduling with stable hash ordering by default. The first health batch is due immediately. Other batches wait for their phase, so allow a full interval for initial coverage. A shorter startup_spread_seconds concentrates phases on subsequent polls too. Leave it unset for maximum smoothing.

Pool admission favors queued hardware health. After three preferred grants, eligible ordinary work gets a turn. Active requests finish normally. Per-method limits share the global ceiling. max_requests_per_second spaces logical request starts across the pool including discovery. Retries use the same permit. Monitor scheduler lag, missed deadlines and pool wait time before raising concurrency.

See also [live IPMI and Redfish validation](live.md).

[Four sensor strategies and 2,000-node range sizing](strategies.md) covers the new single-batch startup behavior.
