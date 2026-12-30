# Data inventory and suitability

The submitted December 10 source has no usable historical training series. The separate ParkFlow occupancy pilot records a digest. The newly downloaded UCI archive contains dataset.csv with the same SHA-256, `f1e28b9c697769a1a05cd20148241b60b1a73fee4907611163efc6fd9d12770a`. This ties the occupancy benchmark to the earlier pilot. SFpark is an additional, independent dataset.

| Source inspected | Decision |
|---|---|
| [UCI Parking Birmingham](https://archive.ics.uci.edu/dataset/482/parking+birmingham) | Historical count, capacity and time by site support short-range occupancy. |
| [SFpark evaluation](https://www.sfmta.com/getting-around/drive-park/demand-responsive-pricing/sfpark-evaluation) | Three garage entry/exit reports measure daily entries. They carry no observed queue waits. |
| [Seattle DOT 2026 metadata](https://data.seattle.gov/api/views/q2e4-e7e5.json) | Paid occupancy, time and blockface coordinates reflect paid activity. Keep separate from physical counts. |
| [LADOT](https://catalog.data.gov/dataset/ladot-parking-meter-occupancy) | Latest sensor states lack a consistently archived history in this extract. |
| [San Diego](https://data.sandiego.gov/datasets/parking-study-occupancy/) | Selected study sites and hourly intervals are unsuitable for the half-hour benchmark. |
| [Telangana](https://data.telangana.gov.in/) | No usable sequence of garage counts with capacity or timed gate queues was identified. Transit schedules alone cannot supply parking labels. |

Only UCI and SFpark files enter training. No synthetic rows, merged city populations, vehicle imagery or individual parking identities enter these benchmarks. A space becoming vacant and being filled between snapshots is invisible to a net count. This is why the demand model uses recorded entries.
