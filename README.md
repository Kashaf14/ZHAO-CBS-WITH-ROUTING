# Zhao CBS Optimizer

A standalone Credit-Based Shaper (CBS) optimization service for
Time-Sensitive Networking (TSN), based on the bandwidth reservation
method proposed by Zhao et al. [1].

The service provides a REST API for computing CBS configurations
and supports integration with the Optimization-as-a-Service (OaaS)
framework.

## Supported Variants

| Optimizer | Routing | Port |
|---|---|---|
| Zhao CBS | Requires predefined routes | 8003 |
| Zhao CBS + Routing | Supports automatic route generation | 8001 |

Automatic route generation uses deterministic shortest-hop routing
before CBS optimization.

## Prerequisites

- Docker and Docker Compose
- [TSN Optimizer Platform](https://github.com/TSNTools/TSN_optimizer_platform)
  containing `usecase_generator.py`

## Quick Start

Set the path to the external TSN library:

```bash
export TSN_LIBRARY_HOST_PATH="/absolute/path/to/TSN_optimizer_platform"
```

Build and start both optimizer services:

```bash
docker compose up --build -d
```

Verify both services using Bash, Python 3 and curl:

```bash
bash verify-services-after-deployment.sh
```

Stop the services:

```bash
docker compose down
```

## API

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health` | Check service availability |
| GET | `/capabilities` | Retrieve optimizer capabilities |
| POST | `/optimize` | Submit an optimization request |

The service accepts OptimizerRequest v1.4 and returns
OptimizerResponse v1.3 for optimization outcomes.

### Example Request

```bash
curl -X POST http://localhost:8001/optimize \
  -H "Content-Type: application/json" \
  --data-binary @tests/fixtures/cbs-paper-tc1-full-8flow-contract.json
```

## Testing

The test suite is available under `tests/`.

Running the complete suite requires the additional dependencies
listed in `requirements-test.txt`, including access to the shared
OaaS validation package.

## References

[1] L. Zhao, Y. Yan, and X. Zhou, "Minimum Bandwidth Reservation
for CBS in TSN With Real-Time QoS Guarantees," IEEE Transactions
on Industrial Informatics, vol. 20, no. 4, pp. 6187–6198, 2024.
https://doi.org/10.1109/TII.2023.3342466