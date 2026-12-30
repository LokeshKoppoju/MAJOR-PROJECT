# Occupancy graph

Use the 29 sites represented in training. Bucket first differences by half-hour. An undirected edge requires Pearson correlation greater than 0.75 and below 0.99999 on each of two disjoint halves of training with at least 140 overlapping samples per half. This yields 92 edges. They express recurring co-movement. Nearby locations, road connections and common ownership cannot be inferred. Aggregated facility identifiers may overlap in coverage.

At each observation use backward as-of joins with an eight-minute limit. Neighbours contribute mean level, mean change and contributing count. Isolated sites get zeros. A one-layer GraphSAGE mean aggregator learns self and neighbour weights jointly using a tanh hidden layer of width 24 and a residual head over 42 epochs. A separate RBF SVR also fits residuals on the learned embeddings. See modules/ml/graph.py and the saved graph artifacts and adjacency lists in the occupancy registry. Both methods were evaluated. Neither beat the selected histogram model on validation.

Three daily SFpark series do not establish a transfer graph for timed arrivals. Birmingham changes cannot identify gate arrivals or service times. Combining these unrelated populations into a graph queue experiment would be misleading.
