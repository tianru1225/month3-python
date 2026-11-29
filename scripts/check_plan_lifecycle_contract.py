import json
import sys
from urllib.request import ProxyHandler, build_opener


def main() -> None:
    bases = sys.argv[1:] or ["http://127.0.0.1:8001", "http://127.0.0.1:5173/api"]
    opener = build_opener(ProxyHandler({}))
    for base in bases:
        with opener.open(base.rstrip("/") + "/openapi.json", timeout=10) as response:
            document = json.load(response)
        paths = document["paths"]
        assert "get" in paths["/projects/{project_id}/plan"]
        assert "post" in paths["/projects/{project_id}/plan-generation"]
        prefix = "/projects/{project_id}/plans/{plan_id}"
        assert "get" in paths[prefix + "/preview"]
        assert "post" in paths[prefix + "/start"]
        assert "get" in paths[prefix + "/today-tasks"]
        assert "post" in paths["/plans/{plan_id}/tasks/{task_id}/evidence"]
        assert "post" in paths["/plans/{plan_id}/tasks/{task_id}/evaluate"]
        schema = document["components"]["schemas"]
        assert {"request_id", "material_id"} == set(schema["GenerationRequest"]["required"])
        assert schema["GenerationRequest"]["additionalProperties"] is False
        assert {"project_id", "preview", "materials", "generation"} <= set(schema["ProjectPlanState"]["properties"])
        assert schema["StartPlanRequest"].get("properties", {}) == {}
        assert schema["StartPlanRequest"]["additionalProperties"] is False
        assert {"plan", "tasks", "can_start", "adjustment_direction"} <= set(
            schema["PlanPreview"]["properties"]
        )
        assert not any("plan-versions" in path for path in paths)
        print(base, "PLAN_LIFECYCLE_CONTRACT_OK")


if __name__ == "__main__":
    main()