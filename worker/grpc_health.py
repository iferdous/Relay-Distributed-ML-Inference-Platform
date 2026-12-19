"""Probe the gRPC worker without importing the inference runtime."""
import argparse

import grpc
from grpc_health.v1 import health_pb2, health_pb2_grpc

from relay.v1 import inference_pb2


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address")
    args = parser.parse_args()
    service = inference_pb2.DESCRIPTOR.services_by_name["Inference"].full_name
    try:
        with grpc.insecure_channel(args.address) as channel:
            response = health_pb2_grpc.HealthStub(channel).Check(
                health_pb2.HealthCheckRequest(service=service), timeout=1
            )
    except grpc.RpcError:
        raise SystemExit(1) from None
    if response.status != health_pb2.HealthCheckResponse.SERVING:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
