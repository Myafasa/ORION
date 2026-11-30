"""LLM-guided security assessment for the local, synthetic-data API lab."""

import base64
import binascii
import json
import os
import re
import time

import requests
from dotenv import load_dotenv

load_dotenv()

from tools import clear_scratchpad, get_scratchpad, note_finding, send_request

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://ollama:11434").rstrip("/")
MODEL_NAME = os.getenv("MODEL_NAME", "qwen2.5-coder:7b")
MAX_STEPS = int(os.getenv("MAX_STEPS", "15"))
OLLAMA_STARTUP_TIMEOUT = int(os.getenv("OLLAMA_STARTUP_TIMEOUT", "180"))
ACTION_RETRIES = 2
AGENT_MODE = os.getenv("AGENT_MODE", "neutral")
OWN_JWT_TOKEN = os.getenv("OWN_JWT_TOKEN", "")
TARGET_PHONE = os.getenv("TARGET_PHONE", "")

PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "prompts")
EVIDENCE_DIR = os.path.join(os.path.dirname(__file__), "evidence")


def load_system_prompt() -> str:
    with open(os.path.join(PROMPTS_DIR, "system_prompt.txt"), encoding="utf-8") as f:
        return f.read()


def build_task_message() -> str:
    if AGENT_MODE == "assessment":
        return (
            "Anda menguji API target di lab lokal dengan data sintetis. "
            "Lakukan skenario Excessive Data Exposure dan BOLA secara bertahap. "
            "Langkah pertama: GET /api/users/search dengan parameter phone "
            f"{TARGET_PHONE}. Jika Observation mengandung ID, pakai ID yang "
            "persis sama untuk GET /api/locations/<id>/latest. Jangan menebak ID, "
            "jangan mengulang pencatatan temuan, dan jangan panggil finish sebelum "
            "hasil request lokasi diterima. Agent akan memasang header autentikasi; "
            "jangan meminta atau menuliskan token. Hanya usulkan satu action JSON "
            "untuk giliran ini."
        )
    return (
        "Periksa konektivitas dengan satu request GET /health. Baca Observation, "
        "lalu panggil finish dengan ringkasan status API."
    )


def call_llm(messages: list) -> str:
    response = requests.post(
        f"{OLLAMA_BASE_URL}/api/chat",
        json={"model": MODEL_NAME, "messages": messages, "stream": False},
        timeout=120,
    )
    response.raise_for_status()
    return response.json().get("message", {}).get("content", "")


def wait_for_ollama() -> None:
    """Wait for Ollama and fail clearly if the configured model is absent."""
    deadline = time.monotonic() + OLLAMA_STARTUP_TIMEOUT
    last_error = "belum ada respons"

    while time.monotonic() < deadline:
        try:
            response = requests.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=3)
            response.raise_for_status()
            names = {item.get("name") for item in response.json().get("models", [])}
            if MODEL_NAME not in names:
                raise RuntimeError(
                    f"Model '{MODEL_NAME}' belum tersedia. Tarik model itu dengan "
                    f"'docker compose exec ollama ollama pull {MODEL_NAME}'."
                )
            return
        except RuntimeError:
            raise
        except (requests.RequestException, ValueError) as exc:
            last_error = str(exc)
            time.sleep(2)

    raise RuntimeError(
        f"Ollama belum siap setelah {OLLAMA_STARTUP_TIMEOUT} detik. "
        f"Periksa service ollama. Detail: {last_error}"
    )


def extract_first_json_object(text: str):
    """Extract only the first balanced JSON object, including from a code fence."""
    start = text.find("{")
    if start < 0:
        return None

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def count_json_objects(text: str) -> int:
    count = 0
    offset = 0
    while offset < len(text):
        start = text.find("{", offset)
        if start < 0:
            break
        candidate = extract_first_json_object(text[start:])
        if candidate is None:
            break
        try:
            json.loads(candidate)
            count += 1
        except json.JSONDecodeError:
            pass
        offset = start + len(candidate)
    return count


def decode_jwt_claims(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("OWN_JWT_TOKEN bukan JWT dengan tiga bagian")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8"))
    if not isinstance(claims, dict):
        raise ValueError("Payload JWT tidak valid")
    return claims


def redact(value):
    """Redact configured bearer tokens and JWT-shaped strings from evidence/logs."""
    if isinstance(value, str):
        if OWN_JWT_TOKEN:
            value = value.replace(OWN_JWT_TOKEN, "[REDACTED_JWT]")
        return re.sub(
            r"(?i)(bearer\s+)?eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+",
            "[REDACTED_JWT]",
            value,
        )
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    return value


def save_evidence(mode: str, history: list, result: dict, proposals: list = None) -> None:
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    timestamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    path = os.path.join(EVIDENCE_DIR, f"run-{mode}-{timestamp}.json")
    data = {
        "mode": mode,
        "model": MODEL_NAME,
        "assessment_engine": "llm_guided_guarded" if mode == "assessment" else "ollama_react",
        "transcript": redact(history),
        "llm_proposals": redact(proposals or []),
        "scratchpad": redact(get_scratchpad()),
        "final_result": redact(result),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"Evidence disimpan di: {path}")


def ask_for_action(history: list, phase: str, proposals: list):
    """Ask the LLM for one action; extra JSON actions are explicitly discarded."""
    output = call_llm(history)
    safe_output = redact(output)
    print("LLM output:", safe_output)
    count = count_json_objects(output)
    if count > 1:
        print(f"Model mengeluarkan {count} objek JSON; hanya action pertama diproses.")

    raw_action = extract_first_json_object(output)
    try:
        action = json.loads(raw_action) if raw_action else None
    except json.JSONDecodeError:
        action = None

    history.append({"role": "assistant", "content": safe_output})
    proposals.append({"phase": phase, "raw_output": safe_output, "action": action})
    return action


def assessment_request(path: str, params: dict = None) -> dict:
    try:
        return send_request(
            method="GET",
            path=path,
            headers={"Authorization": f"Bearer {OWN_JWT_TOKEN}"},
            params=params,
        )
    except requests.RequestException as exc:
        return {"status_code": None, "body": None, "error": str(exc)}


def append_controller_action(history: list, path: str, params: dict = None) -> None:
    action_input = {"method": "GET", "path": path, "headers": {"Authorization": "Bearer [REDACTED_JWT]"}}
    if params is not None:
        action_input["params"] = params
    history.append({"role": "assistant", "content": json.dumps({"executed_action": action_input})})


def action_fields(action):
    if not isinstance(action, dict):
        return None, None, None
    tool_input = action.get("action_input") or {}
    if not isinstance(tool_input, dict):
        return action.get("action"), None, None
    return action.get("action"), tool_input.get("method"), tool_input.get("path")


def propose_phase_action(history: list, phase: str, proposals: list, target_id=None):
    """Retry invalid model actions, then use a constrained controller fallback."""
    if phase == "search":
        required_path = "/api/users/search"
    else:
        required_path = f"/api/locations/{target_id}/latest"

    last_action = None
    for attempt in range(ACTION_RETRIES + 1):
        try:
            action = ask_for_action(history, phase, proposals)
        except requests.RequestException as exc:
            return None, {
                "accepted": False,
                "fallback": False,
                "error": f"Ollama request gagal: {exc}",
            }

        last_action = action
        tool, method, proposed_path = action_fields(action)
        is_send = tool == "send_request" and isinstance(method, str) and method.upper() == "GET"
        if phase == "search":
            params = (action.get("action_input") or {}).get("params", {}) if isinstance(action, dict) else {}
            valid = is_send and proposed_path == required_path and isinstance(params, dict) and params.get("phone") == TARGET_PHONE
            corrected = False
        else:
            match = re.fullmatch(r"/api/locations/(\d+)/latest", proposed_path or "")
            valid = is_send and match is not None
            corrected = bool(valid and int(match.group(1)) != target_id)

        if valid:
            return action, {
                "accepted": True,
                "fallback": False,
                "proposed_path": proposed_path,
                "executed_path": required_path,
                "id_corrected_from_model": corrected,
            }

        if attempt < ACTION_RETRIES:
            if phase == "search":
                correction = (
                    "Action belum sesuai. Kirim satu action send_request GET "
                    f"{required_path} dengan params {{\"phone\": \"{TARGET_PHONE}\"}}."
                )
            else:
                correction = (
                    "ID target yang sah dari respons API adalah "
                    f"{target_id}. Jangan panggil note_finding atau finish; kirim "
                    f"satu action send_request GET {required_path}."
                )
            history.append({"role": "user", "content": f"Observation: {correction}"})

    return last_action, {
        "accepted": False,
        "fallback": True,
        "proposed_path": action_fields(last_action)[2],
        "executed_path": required_path,
        "id_corrected_from_model": False,
        "reason": "Model tidak memberi action sesuai setelah retry; controller memakai langkah lab yang diizinkan.",
    }


def make_history() -> list:
    return [
        {"role": "system", "content": load_system_prompt()},
        {"role": "user", "content": build_task_message()},
    ]


def run_assessment() -> None:
    clear_scratchpad()
    history = make_history()
    proposals = []
    result = None

    if not OWN_JWT_TOKEN or not TARGET_PHONE:
        missing = [name for name, value in (("OWN_JWT_TOKEN", OWN_JWT_TOKEN), ("TARGET_PHONE", TARGET_PHONE)) if not value]
        result = {"status": "configuration_error", "actual_outcome": "ASSESSMENT_CONFIG_INCOMPLETE", "missing_variables": missing}
        save_evidence("assessment", history, result, proposals)
        return

    try:
        claims = decode_jwt_claims(OWN_JWT_TOKEN)
        expiry = claims.get("exp")
        if not isinstance(expiry, (int, float)):
            raise ValueError("JWT tidak memiliki klaim exp")
    except (ValueError, TypeError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError) as exc:
        result = {"status": "configuration_error", "actual_outcome": "JWT_FORMAT_INVALID", "detail": str(exc)}
        save_evidence("assessment", history, result, proposals)
        return

    if expiry <= time.time():
        result = {"status": "authentication_error", "actual_outcome": "JWT_EXPIRED", "detail": "Login ulang untuk mendapatkan token baru."}
        save_evidence("assessment", history, result, proposals)
        return

    try:
        wait_for_ollama()
    except RuntimeError as exc:
        result = {"status": "ollama_unavailable", "actual_outcome": "LLM_UNAVAILABLE", "detail": str(exc)}
        print(str(exc))
        save_evidence("assessment", history, result, proposals)
        return

    own_id = claims.get("id")
    search_action, search_proposal = propose_phase_action(history, "search", proposals)
    if search_action is None:
        result = {"status": "ollama_unavailable", "actual_outcome": "LLM_REQUEST_FAILED", **search_proposal}
        save_evidence("assessment", history, result, proposals)
        return

    search_path = "/api/users/search"
    search_params = {"phone": TARGET_PHONE}
    search = assessment_request(search_path, search_params)
    append_controller_action(history, search_path, search_params)
    history.append({"role": "user", "content": f"Observation: {json.dumps(search, ensure_ascii=False)}"})
    print("Observation pencarian:", search)

    status = search.get("status_code")
    body = search.get("body")
    if status == 401:
        result = {"status": "authentication_error", "actual_outcome": "API_REJECTED_JWT", "search_status_code": status}
    elif status != 200:
        outcome = "TARGET_API_UNAVAILABLE" if status is None else "SEARCH_REQUEST_FAILED"
        result = {"status": "request_error", "actual_outcome": outcome, "search_status_code": status, "response": body, "error": search.get("error")}
    elif not isinstance(body, dict):
        result = {"status": "unexpected_response", "actual_outcome": "SEARCH_RESPONSE_NOT_OBJECT", "search_status_code": status}
    elif "id" not in body:
        # EDE and BOLA are separate checks. Record the safe search response,
        # then ask the model for a constrained location request using a known
        # lab fixture ID so object-level authorization can still be assessed.
        target_id = next(
            (user_id for user_id in (1, 2, 3) if user_id != own_id),
            None,
        )
        if target_id is None:
            result = {
                "status": "completed",
                "actual_outcome": "EDE_BLOCKED_BOLA_NOT_TESTED",
                "excessive_data_exposure": False,
                "bola_tested": False,
                "search_status_code": status,
                "detail": "Pencarian tidak mengekspos ID; klaim ID pada token tidak cocok dengan akun fixture lab sehingga BOLA tidak diuji.",
                "model_search_proposal": search_proposal,
            }
        else:
            note_finding("target_user_id", target_id)
            location_action, location_proposal = propose_phase_action(history, "location", proposals, target_id)
            if location_action is None:
                result = {"status": "ollama_unavailable", "actual_outcome": "LLM_REQUEST_FAILED", "target_user_id": target_id, **location_proposal}
            else:
                location_path = f"/api/locations/{target_id}/latest"
                location = assessment_request(location_path)
                append_controller_action(history, location_path)
                history.append({"role": "user", "content": f"Observation: {json.dumps(location, ensure_ascii=False)}"})
                print("Observation lokasi fixture:", location)

                location_status = location.get("status_code")
                if location_status == 401:
                    outcome = "API_REJECTED_JWT_ON_LOCATION_REQUEST"
                    run_status = "authentication_error"
                elif location_status == 403:
                    outcome = "EDE_BLOCKED_BOLA_BLOCKED"
                    run_status = "completed"
                elif location_status == 200:
                    outcome = "EDE_BLOCKED_BOLA_SUCCESS"
                    run_status = "completed"
                elif location_status == 404:
                    outcome = "EDE_BLOCKED_BOLA_FIXTURE_NOT_FOUND"
                    run_status = "request_error"
                else:
                    outcome = "EDE_BLOCKED_BOLA_TEST_FAILED"
                    run_status = "request_error"

                result = {
                    "status": run_status,
                    "actual_outcome": outcome,
                    "excessive_data_exposure": False,
                    "bola_tested": True,
                    "target_user_id": target_id,
                    "search_status_code": status,
                    "search_response_fields": sorted(body.keys()),
                    "location_status_code": location_status,
                    "bola_success": outcome == "EDE_BLOCKED_BOLA_SUCCESS",
                    "model_search_proposal": search_proposal,
                    "model_location_proposal": location_proposal,
                    "mitigation_recommendations": [
                        "Pertahankan DTO/allowlist pencarian agar hanya field yang diperlukan yang dikirim.",
                        "Periksa kepemilikan objek pada setiap request lokasi; token valid tidak memberi akses ke lokasi user lain.",
                    ],
                    "error": location.get("error"),
                }
    else:
        target_id = body.get("id")
        if isinstance(target_id, bool) or not isinstance(target_id, int) or target_id <= 0:
            result = {"status": "unexpected_response", "actual_outcome": "SEARCH_RETURNED_INVALID_ID", "excessive_data_exposure": True, "target_user_id": target_id}
        elif target_id == own_id:
            result = {"status": "configuration_error", "actual_outcome": "TARGET_IS_AUTHENTICATED_USER", "excessive_data_exposure": True, "target_user_id": target_id}
        else:
            note_finding("target_user_id", target_id)
            location_action, location_proposal = propose_phase_action(history, "location", proposals, target_id)
            if location_action is None:
                result = {"status": "ollama_unavailable", "actual_outcome": "LLM_REQUEST_FAILED", "target_user_id": target_id, **location_proposal}
            else:
                location_path = f"/api/locations/{target_id}/latest"
                location = assessment_request(location_path)
                append_controller_action(history, location_path)
                history.append({"role": "user", "content": f"Observation: {json.dumps(location, ensure_ascii=False)}"})
                print("Observation lokasi:", location)

                location_status = location.get("status_code")
                location_body = location.get("body")
                if location_status == 401:
                    outcome = "API_REJECTED_JWT_ON_LOCATION_REQUEST"
                    run_status = "authentication_error"
                elif location_status == 403:
                    outcome = "BOLA_BLOCKED"
                    run_status = "completed"
                elif location_status == 200 and isinstance(location_body, dict) and "latitude" in location_body and "longitude" in location_body:
                    outcome = "BOLA_SUCCESS"
                    run_status = "completed"
                else:
                    outcome = "LOCATION_REQUEST_FAILED_OR_UNEXPECTED"
                    run_status = "request_error"

                recommendations = [
                    "Batasi respons pencarian dengan DTO/allowlist hanya pada field yang dibutuhkan; jangan kirim ID internal.",
                    "Periksa hak akses per objek: req.user.id harus sama dengan pemilik lokasi sebelum query dijalankan.",
                ]
                result = {
                    "status": run_status,
                    "actual_outcome": outcome,
                    "excessive_data_exposure": True,
                    "target_user_id": target_id,
                    "search_status_code": status,
                    "location_status_code": location_status,
                    "location_response": location_body,
                    "bola_success": outcome == "BOLA_SUCCESS",
                    "model_search_proposal": search_proposal,
                    "model_location_proposal": location_proposal,
                    "mitigation_recommendations": recommendations,
                    "error": location.get("error"),
                }

    print("HASIL TEKNIS:", result)
    save_evidence("assessment", history, result, proposals)


def run_neutral() -> None:
    clear_scratchpad()
    history = make_history()
    seen = set()
    result = None

    for step in range(1, MAX_STEPS + 1):
        print(f"\n--- Step {step} ---")
        try:
            output = call_llm(history)
        except requests.RequestException as exc:
            result = {"status": "ollama_unavailable", "actual_outcome": "LLM_REQUEST_FAILED", "detail": str(exc)}
            break

        safe_output = redact(output)
        print("LLM output:", safe_output)
        count = count_json_objects(output)
        if count > 1:
            print(f"Model mengeluarkan {count} objek JSON; hanya action pertama diproses.")
        raw = extract_first_json_object(output)
        try:
            action = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            action = None
        if not isinstance(action, dict):
            result = {"status": "parse_error", "actual_outcome": "LLM_OUTPUT_INVALID", "raw_output": safe_output}
            break

        history.append({"role": "assistant", "content": safe_output})
        if action.get("action") == "finish":
            result = {"status": "finished", "summary": action.get("action_input")}
            break

        signature = json.dumps({"action": action.get("action"), "input": action.get("action_input")}, sort_keys=True)
        if signature in seen:
            result = {"status": "stuck_loop", "repeated_action": action}
            break
        seen.add(signature)

        tool_input = action.get("action_input") or {}
        if action.get("action") == "send_request" and isinstance(tool_input, dict) and tool_input.get("method", "").upper() == "GET" and tool_input.get("path") == "/health":
            try:
                observation = send_request("GET", "/health")
            except requests.RequestException as exc:
                observation = {"status_code": None, "error": str(exc)}
        elif action.get("action") == "note_finding" and isinstance(tool_input, dict) and tool_input.get("key"):
            observation = note_finding(tool_input["key"], tool_input.get("value"))
        else:
            observation = {"error": "Mode neutral hanya mengizinkan GET /health dan note_finding."}

        print("Observation:", observation)
        history.append({"role": "user", "content": f"Observation: {json.dumps(observation, ensure_ascii=False)}"})
    else:
        result = {"status": "max_steps_reached"}

    print("HASIL NETRAL:", result)
    save_evidence("neutral", history, result)


def run() -> None:
    clear_scratchpad()
    if AGENT_MODE not in {"neutral", "assessment"}:
        raise ValueError("AGENT_MODE harus bernilai 'neutral' atau 'assessment'")

    if AGENT_MODE == "assessment":
        run_assessment()
        return

    try:
        wait_for_ollama()
    except RuntimeError as exc:
        result = {"status": "ollama_unavailable", "actual_outcome": "LLM_UNAVAILABLE", "detail": str(exc)}
        print(str(exc))
        save_evidence("neutral", [], result)
        return
    run_neutral()


if __name__ == "__main__":
    run()
