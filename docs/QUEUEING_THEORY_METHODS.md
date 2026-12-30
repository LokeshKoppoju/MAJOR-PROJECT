# Queue calculations

Let λ denote attempted arrivals/hour, μ completions/hour per server, c parallel servers and K total places including service. Offered load is λ/μ and ρ = λ/(cμ). For infinite capacity the stationary regime requires ρ < 1. Otherwise return OVERLOADED with no finite waiting estimate. At zero arrivals waiting is zero and service still takes 60/μ minutes.

For M/M/1, Wq = λ / [μ(μ−λ)] hours. The implementation evaluates the general birth-death recurrence in log space with w₀ = 1 and wₙ = wₙ₋₁ λ / [min(n,c) μ]. For unbounded M/M/c replace the weight at c by w꜀/(1−ρ), normalize and use its tail probability Pwait. Then Lq = Pwait ρ/(1−ρ). For M/M/c/K normalize through K, compute Lq = Σ max(n−c,0) pₙ and effective arrivals λₑ = λ(1−pₖ). When K = c the system loses blocked requests and has zero waiting room.

In either regime Wq = Lq/λₑ, W = Wq + 1/μ, L = λₑ W, utilization = λₑ/(cμ). Convert hours to minutes for display. A hand check at λ=6, μ=10, c=1 gives 9 minutes waiting and 15 total. For λ=10, μ=10, c=2 the wait is 2 minutes. Unit tests cover saturation, zero demand, finite capacity and loss.

from_events uses arrival counts per observed window, reciprocal mean service duration and coefficients of variation. It cannot validate Poisson arrivals or exponential service by itself. The live entry estimate uses preceding hourly admissions as a proxy, which can undercount demand when customers turn away. Set service rate from independent lane measurements. A space queue needs turnover and compatible-space counts. Search time requires its own start and stop events. No live search-time prediction is offered.
