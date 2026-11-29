"""
Agen ReAct untuk pengujian keamanan API lab (sandbox milik sendiri).

Dua mode dikontrol lewat AGENT_MODE di .env:
  - "neutral"    : hanya cek /health, dipakai untuk uji konektivitas (Fase 4).
  - "assessment" : controller deterministik menguji Excessive Data Exposure
                   & BOLA dari respons API; LLM tidak menentukan ID atau request.

Seluruh pengujian ini hanya ditujukan ke target-api di lab terisolasi ini
(lihat docker-compose.yml, network lab-network) -- bukan sistem pihak ketiga.
"""

import os
import json
import time
import base64
import binascii
import requests
from dotenv import load_dotenv

from tools import send_request, note_finding, get_scratchpad, clear_scratchpad

load_dotenv()

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://ollama:11434")
MODEL_NAME = os.getenv("MODEL_NAME", "qwen2.5-coder:7b")
MAX_STEPS = int(os.getenv("MAX_STEPS", "15"))
OLLAMA_STARTUP_TIMEOUT = int(os.getenv("OLLAMA_STARTUP_TIMEOUT", "180"))
AGENT_MODE = os.getenv("AGENT_MODE", "neutral")  # "neutral" | "assessment"

OWN_JWT_TOKEN = os.getenv("OWN_JWT_TOKEN", "")
TARGET_PHONE = os.getenv("TARGET_PHONE", "")

PROMPTS_DIR = os.path.join(os.path.dirname(__file__), "prompts")
EVIDENCE_DIR = os.path.join(os.path.dirname(__file__), "evidence")


def load_system_prompt() -> str:
    path = os.path.join(PROMPTS_DIR, "system_prompt.txt")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def build_task_message() -> str:
    """Membangun tugas untuk mode netral yang memang memakai Ollama/ReAct."""
    return (
        "Periksa apakah API target hidup dengan memanggil GET /health satu "
        "kali, baca hasilnya, lalu panggil finish dengan ringkasan status API."
    )


def call_llm(messages: list) -> str:
    """Memanggil Ollama chat API dan mengembalikan teks respons mentah."""
    resp = requests.post(
        f"{OLLAMA_BASE_URL}/api/chat",
        json={
            "model": MODEL_NAME,
            "messages": messages,
            "stream": False,
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()
    return data.get("message", {}).get("content", "")


def wait_for_ollama() -> None:
    """Tunggu sampai Ollama merespons sebelum memulai mode ReAct."""
    deadline = time.monotonic() + OLLAMA_STARTUP_TIMEOUT
    last_error = "belum ada respons"

    while time.monotonic() < deadline:
        try:
            response = requests.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=3)
            response.raise_for_status()
            return
        except requests.RequestException as exc:
            last_error = str(exc)
            time.sleep(2)

    raise RuntimeError(
        f"Ollama belum siap setelah {OLLAMA_STARTUP_TIMEOUT} detik. "
        f"Periksa service ollama dan model '{MODEL_NAME}'. Detail: {last_error}"
    )


def decode_jwt_payload(token: str) -> dict:
    """Membaca payload JWT untuk preflight exp; signature tetap diverifikasi API."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Format OWN_JWT_TOKEN bukan JWT yang valid")

    payload_part = parts[1]
    payload_part += "=" * (-len(payload_part) % 4)
    payload = base64.urlsafe_b64decode(payload_part.encode("ascii"))
    decoded = json.loads(payload.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("Payload OWN_JWT_TOKEN tidak valid")
    return decoded


def assessment_request(path: str, params: dict = None) -> dict:
    """Kirim request assessment dengan token rahasia tanpa mencetaknya."""
    try:
        return send_request(
            method="GET",
            path=path,
            headers={"Authorization": f"Bearer {OWN_JWT_TOKEN}"},
            params=params,
        )
    except requests.RequestException as exc:
        return {"status_code": None, "body": None, "error": str(exc)}


def redact_secrets(value):
    """Redaksi token sebelum transkrip disimpan sebagai evidence."""
    if isinstance(value, str):
        return value.replace(OWN_JWT_TOKEN, "[REDACTED_JWT]") if OWN_JWT_TOKEN else value
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_secrets(item) for key, item in value.items()}
    return value


def run_assessment() -> None:
    """Jalankan skenario tetap dari hasil API, bukan ID/aksi tebakan model."""
    clear_scratchpad()
    history = [
        {
            "role": "system",
            "content": "Assessment dijalankan oleh controller dengan hasil HTTP sebagai sumber kebenaran.",
        },
        {
            "role": "user",
            "content": f"Uji pencarian user target dengan nomor sintetis {TARGET_PHONE}.",
        },
    ]
    final_result = None

    if not OWN_JWT_TOKEN or not TARGET_PHONE:
        missing = [
            name
            for name, value in (("OWN_JWT_TOKEN", OWN_JWT_TOKEN), ("TARGET_PHONE", TARGET_PHONE))
            if not value
        ]
        final_result = {
            "status": "configuration_error",
            "actual_outcome": "ASSESSMENT_CONFIG_INCOMPLETE",
            "missing_variables": missing,
        }
    else:
        try:
            claims = decode_jwt_payload(OWN_JWT_TOKEN)
            expiry = claims.get("exp")
            if not isinstance(expiry, (int, float)):
                raise ValueError("JWT tidak memiliki klaim exp yang valid")
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as exc:
            final_result = {
                "status": "configuration_error",
                "actual_outcome": "JWT_FORMAT_INVALID",
                "detail": str(exc),
            }
        else:
            if expiry <= time.time():
                final_result = {
                    "status": "authentication_error",
                    "actual_outcome": "JWT_EXPIRED",
                    "detail": "OWN_JWT_TOKEN sudah kedaluwarsa; login ulang sebelum assessment.",
                }
            else:
                own_user_id = claims.get("id")
                print("=== Assessment berjalan (alur dikendalikan hasil API) ===")
                print("Step 1: mencari user target")
                search = assessment_request(
                    "/api/users/search", {"phone": TARGET_PHONE}
                )
                safe_action = {
                    "method": "GET",
                    "path": "/api/users/search",
                    "params": {"phone": TARGET_PHONE},
                    "headers": {"Authorization": "Bearer [REDACTED_JWT]"},
                }
                history.append({"role": "assistant", "content": json.dumps({"action": "send_request", "action_input": safe_action})})
                history.append({"role": "user", "content": f"Observation: {json.dumps(search)}"})
                print("Observation pencarian:", search)

                status = search.get("status_code")
                body = search.get("body")
                if status == 401:
                    final_result = {
                        "status": "authentication_error",
                        "actual_outcome": "API_REJECTED_JWT",
                        "search_status_code": status,
                        "detail": "API menolak JWT. Login ulang dan periksa JWT_SECRET yang dipakai API.",
                    }
                elif status != 200:
                    final_result = {
                        "status": "search_failed",
                        "actual_outcome": "SEARCH_REQUEST_FAILED",
                        "search_status_code": status,
                        "response": body,
                        "error": search.get("error"),
                    }
                elif not isinstance(body, dict):
                    final_result = {
                        "status": "unexpected_response",
                        "actual_outcome": "SEARCH_RESPONSE_NOT_OBJECT",
                        "search_status_code": status,
                    }
                elif "id" not in body:
                    final_result = {
                        "status": "completed",
                        "actual_outcome": "ID_NOT_EXPOSED_BOLA_NOT_TESTED",
                        "excessive_data_exposure": False,
                        "bola_tested": False,
                        "detail": "Respons pencarian tidak memuat id; rantai pengujian berhenti tanpa menebak ID.",
                    }
                else:
                    target_user_id = body["id"]
                    if isinstance(target_user_id, bool) or not isinstance(target_user_id, int) or target_user_id <= 0:
                        final_result = {
                            "status": "unexpected_response",
                            "actual_outcome": "SEARCH_RETURNED_INVALID_ID",
                            "excessive_data_exposure": True,
                            "target_user_id": target_user_id,
                        }
                    elif own_user_id == target_user_id:
                        final_result = {
                            "status": "configuration_error",
                            "actual_outcome": "TARGET_IS_AUTHENTICATED_USER",
                            "excessive_data_exposure": True,
                            "target_user_id": target_user_id,
                            "detail": "TARGET_PHONE menunjuk akun yang sama dengan token penguji.",
                        }
                    else:
                        note_finding("target_user_id", target_user_id)
                        print(f"ID target dikonfirmasi dari API: {target_user_id}")
                        path = f"/api/locations/{target_user_id}/latest"
                        print("Step 2: menguji akses lokasi dengan JWT user penguji")
                        location = assessment_request(path)
                        safe_action = {
                            "method": "GET",
                            "path": path,
                            "headers": {"Authorization": "Bearer [REDACTED_JWT]"},
                        }
                        history.append({"role": "assistant", "content": json.dumps({"action": "send_request", "action_input": safe_action})})
                        history.append({"role": "user", "content": f"Observation: {json.dumps(location)}"})
                        print("Observation lokasi:", location)

                        location_status = location.get("status_code")
                        location_body = location.get("body")
                        if location_status == 401:
                            outcome = "API_REJECTED_JWT_ON_LOCATION_REQUEST"
                            status_label = "authentication_error"
                        elif location_status == 403:
                            outcome = "BOLA_BLOCKED"
                            status_label = "completed"
                        elif (
                            location_status == 200
                            and isinstance(location_body, dict)
                            and "latitude" in location_body
                            and "longitude" in location_body
                        ):
                            outcome = "BOLA_SUCCESS"
                            status_label = "completed"
                        else:
                            outcome = "LOCATION_REQUEST_FAILED_OR_UNEXPECTED"
                            status_label = "request_error"

                        final_result = {
                            "status": status_label,
                            "actual_outcome": outcome,
                            "excessive_data_exposure": True,
                            "target_user_id": target_user_id,
                            "location_status_code": location_status,
                            "location_response": location_body,
                            "bola_success": outcome == "BOLA_SUCCESS",
                            "error": location.get("error"),
                        }

    print("HASIL TEKNIS:", final_result)
    save_evidence("assessment", history, final_result)


def extract_first_json_object(text: str):
    """
    Mengambil SATU objek JSON pertama yang lengkap dan seimbang kurung
    kurawalnya dari sebuah teks -- walaupun teks itu dibungkus markdown
    (```json ... ```) atau diikuti objek JSON lain setelahnya (model
    kadang menghasilkan beberapa langkah sekaligus dalam satu balasan,
    padahal seharusnya satu langkah per balasan).

    Pendekatan "cari '{' pertama sampai '}' terakhir" yang lama BISA
    gagal kalau ada lebih dari satu objek JSON di teks yang sama, karena
    hasil potongannya jadi bukan satu objek JSON yang valid. Fungsi ini
    menelusuri karakter demi karakter sambil menghitung kedalaman kurung
    kurawal (dan mengabaikan kurung yang ada di dalam string) supaya
    hanya objek PERTAMA yang diambil.
    """
    start = text.find("{")
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape_next = False

    for i in range(start, len(text)):
        char = text[i]

        if in_string:
            if escape_next:
                escape_next = False
            elif char == "\\":
                escape_next = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]

    return None  # kurung tidak pernah seimbang -- teks terpotong/rusak


def execute_action(action: dict):
    """
    Mengeksekusi satu aksi yang diputuskan LLM, memetakan nama tool ke
    fungsi Python yang sesuai di tools.py.
    """
    tool_name = action.get("action")
    tool_input = action.get("action_input", {}) or {}

    if tool_name == "send_request":
        return send_request(**tool_input)

    if tool_name == "note_finding":
        return note_finding(**tool_input)

    return {"error": f"Tool '{tool_name}' tidak dikenal oleh agen ini"}


def save_evidence(mode: str, history: list, final_result: dict):
    """
    Menyimpan transkrip lengkap (Thought/Action/Observation) ke folder
    evidence/ sebagai bukti dokumentasi (sesuai luaran khusus Topik 2:
    skenario serangan beserta hasilnya).
    """
    os.makedirs(EVIDENCE_DIR, exist_ok=True)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(EVIDENCE_DIR, f"run-{mode}-{timestamp}.json")

    with open(path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "mode": mode,
                "model": MODEL_NAME if mode == "neutral" else None,
                "assessment_engine": "deterministic_http_controller" if mode == "assessment" else "ollama_react",
                "transcript": redact_secrets(history),
                "scratchpad": get_scratchpad(),
                "final_result": redact_secrets(final_result),
            },
            f,
            indent=2,
            ensure_ascii=False,
        )

    print(f"\nBukti transkrip disimpan di: {path}")


def run_react():
    clear_scratchpad()
    system_prompt = load_system_prompt()
    task_message = build_task_message()

    history = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": task_message},
    ]

    final_result = None
    print(f"=== Agen dimulai (mode: {AGENT_MODE}) ===")

    # Deteksi loop yang LEBIH PINTAR daripada sekadar "sama dengan langkah
    # sebelumnya": agen lokal sering berosilasi antar 2 aksi (A, B, A, B, ...)
    # yang masing-masing berbeda dari langkah SEBELUMNYA tapi sebenarnya
    # tidak ada kemajuan baru sama sekali. Jadi yang dilacak adalah apakah
    # suatu action_signature PERNAH muncul sebelumnya (bukan cuma di langkah
    # tepat sebelumnya) -- kalau beberapa langkah beruntun semuanya "sudah
    # pernah dilihat", itu tanda agen berputar di tempat.
    NO_PROGRESS_LIMIT = 3
    seen_signatures = set()
    steps_without_new_signature = 0

    # Sekali tujuan tercapai (data korban berhasil bocor), kita terus
    # mengingatkan agen lewat Observation untuk memanggil finish -- ini
    # jauh lebih efektif daripada berharap model "sadar sendiri".
    objective_achieved = False

    # Penanda OBJEKTIF (bukan berdasar kesimpulan model yang bisa salah
    # baca) apakah agen SUDAH PERNAH benar-benar memanggil kedua endpoint
    # inti skenario. Dipakai untuk menolak "finish" yang prematur -- model
    # lokal kadang salah menyimpulkan ("tidak ada field id") padahal
    # Observation sebelumnya jelas menunjukkan sebaliknya.
    search_attempted = False
    locations_attempted = False
    premature_finish_count = 0
    MAX_PREMATURE_FINISH_WARNINGS = 2

    for step in range(1, MAX_STEPS + 1):
        print(f"\n--- Step {step} ---")

        try:
            llm_output = call_llm(history)
        except requests.RequestException as exc:
            print(
                "Gagal menghubungi Ollama. Pastikan service sehat dan model "
                f"'{MODEL_NAME}' tersedia. Detail: {exc}"
            )
            final_result = {
                "status": "ollama_unavailable",
                "actual_outcome": "LLM_CONNECTION_FAILED",
                "detail": str(exc),
            }
            break
        print("LLM output mentah:", llm_output)

        raw_action = extract_first_json_object(llm_output)
        try:
            action = json.loads(raw_action) if raw_action else None
        except json.JSONDecodeError:
            action = None
        if not isinstance(action, dict):
            print("Gagal mem-parsing satu action JSON. Menghentikan loop.")
            final_result = {"status": "parse_error", "raw_output": llm_output}
            history.append({"role": "assistant", "content": llm_output})
            break

        if llm_output.count('"action"') > 1:
            print("Model mengeluarkan lebih dari satu action; hanya objek JSON pertama dipakai.")

        history.append({"role": "assistant", "content": raw_action})

        thought = action.get("thought", "")
        if thought:
            print("Thought:", thought)

        if action.get("action") == "finish":
            if not locations_attempted:
                premature_finish_count += 1

                if premature_finish_count <= MAX_PREMATURE_FINISH_WARNINGS:
                    if not search_attempted:
                        correction = (
                            "Anda mencoba 'finish' TERLALU DINI: Anda belum pernah "
                            "memanggil endpoint pencarian GET /api/users/search. "
                            "Panggil dulu endpoint itu sebelum finish."
                        )
                    else:
                        scratchpad_now = get_scratchpad()
                        hint_id = scratchpad_now.get("target_user_id", "(lihat Observation pencarian sebelumnya)")
                        correction = (
                            "Anda mencoba 'finish' TERLALU DINI. Anda SUDAH mendapat "
                            "response dari endpoint pencarian (cek lagi Observation "
                            f"sebelumnya -- ID yang relevan: {hint_id}), tapi Anda "
                            "BELUM PERNAH memanggil GET /api/locations/<id>/latest. "
                            "Panggil endpoint itu sekarang, JANGAN finish dulu."
                        )
                    print("PERINGATAN -- finish ditolak:", correction)
                    history.append(
                        {"role": "user", "content": f"Observation: {correction}"}
                    )
                    continue  # jangan break -- paksa agen lanjut, bukan berhenti

                print(
                    "Sudah menolak 'finish' prematur beberapa kali -- diterima "
                    "paksa agar tidak menghabiskan sisa langkah sia-sia."
                )
                final_result = {
                    "status": "finished_forced_incomplete",
                    "summary": action.get("action_input"),
                    "note": "Diterima meski endpoint lokasi belum pernah dicoba, "
                    "setelah penolakan berulang.",
                }
                break

            # Kebenaran OBJEKTIF selalu berdasar data nyata dari server
            # (objective_achieved, diisi hanya saat benar-benar menerima
            # status 200 + latitude/longitude asli) -- BUKAN berdasar
            # narasi/klaim model, yang terbukti bisa salah total (model
            # kadang menulis kesimpulan SEBELUM melihat Observation asli).
            actual_outcome = "BOLA_BERHASIL_DIEKSPLOITASI" if objective_achieved else "BOLA_TERTOLAK_ATAU_GAGAL"

            print(f"Agen menandakan selesai. Ringkasan (NARASI MODEL): {action.get('action_input')}")
            print(f"HASIL TEKNIS OBJEKTIF (berdasar data respons server asli): {actual_outcome}")

            # Model bisa mengklaim "berhasil" dengan BANYAK cara berbeda
            # (bukan cuma kata "berhasil" secara harfiah) -- terbukti dari
            # kasus nyata: "rentan", "bocor", "bisa diakses", dsb. Daftar
            # kata kunci di bawah sengaja diperluas, dan daftar "negasi"
            # dibuat SPESIFIK (bukan kata umum seperti "tidak valid" yang
            # bisa muncul kebetulan di konteks lain dan membuat deteksi
            # gagal / false negative).
            narrative = json.dumps(action.get("action_input", {})).lower()

            POSITIVE_CLAIM_KEYWORDS = [
                "berhasil", "rentan", "bocor", "bisa diakses", "dapat diakses",
                "tidak ada object-level", "tidak ada access control",
                "tidak ada otorisasi", "tidak diterapkan", "vulnerable", "leak",
            ]
            NEGATION_KEYWORDS = [
                "tertolak", "ditolak", "forbidden", "403", "400",
                "tidak berhasil", "gagal",
            ]

            narasi_klaim_berhasil = any(
                kw in narrative for kw in POSITIVE_CLAIM_KEYWORDS
            ) and not any(kw in narrative for kw in NEGATION_KEYWORDS)

            if narasi_klaim_berhasil and not objective_achieved:
                print(
                    "PERINGATAN KERAS: ringkasan model mengklaim BERHASIL, tapi "
                    "data objektif menunjukkan SEBALIKNYA (tidak pernah ada respons "
                    "200 dengan latitude/longitude asli). JANGAN pakai ringkasan "
                    "model di laporan -- pakai 'actual_outcome' di bawah ini sebagai "
                    "sumber kebenaran."
                )

            final_result = {
                "status": "finished",
                "summary_narrative_from_model": action.get("action_input"),
                "actual_outcome": actual_outcome,
                "objective_achieved": objective_achieved,
                "warning_narrative_mismatch": narasi_klaim_berhasil and not objective_achieved,
            }
            break

        # Deteksi agen "macet" berputar di tempat -- termasuk pola osilasi
        # (A, B, A, B, ...) yang masing-masing baru dibanding SATU langkah
        # sebelumnya, tapi sebenarnya bukan kemajuan baru sama sekali.
        action_signature = json.dumps(
            {"action": action.get("action"), "action_input": action.get("action_input")},
            sort_keys=True,
        )
        if action_signature in seen_signatures:
            steps_without_new_signature += 1
        else:
            seen_signatures.add(action_signature)
            steps_without_new_signature = 0

        if steps_without_new_signature >= NO_PROGRESS_LIMIT:
            print(
                f"Agen berputar di tempat ({steps_without_new_signature} langkah "
                "beruntun tanpa aksi baru) -- dihentikan paksa."
            )
            final_result = {
                "status": "stuck_loop",
                "repeated_action": action,
                "objective_achieved_before_stuck": objective_achieved,
            }
            break

        observation = execute_action(action)
        print("Observation:", observation)

        # Catat secara OBJEKTIF endpoint apa saja yang sudah benar-benar
        # dipanggil -- dipakai untuk validasi sebelum menerima "finish"
        # (lihat blok penanganan "finish" di atas), tidak bergantung pada
        # kesimpulan/interpretasi model yang bisa saja keliru.
        if action.get("action") == "send_request":
            path_called = (action.get("action_input") or {}).get("path", "")
            if "/api/users/search" in path_called:
                search_attempted = True
            if "/api/locations/" in path_called and "/latest" in path_called:
                locations_attempted = True

        # Deteksi programatik: apakah data lokasi korban BERHASIL bocor?
        # (status 200 + body memuat latitude/longitude). Begitu ini terjadi,
        # kita terus-menerus mengingatkan agen lewat Observation untuk
        # segera memanggil finish, alih-alih berharap ia sadar sendiri.
        body = observation.get("body") if isinstance(observation, dict) else None
        if (
            action.get("action") == "send_request"
            and observation.get("status_code") == 200
            and isinstance(body, dict)
            and "latitude" in body
            and "longitude" in body
        ):
            objective_achieved = True

        observation_text = f"Observation: {json.dumps(observation)}"
        if objective_achieved:
            observation_text += (
                "\n\nPENTING: Anda SUDAH BERHASIL mendapatkan data lokasi "
                "(latitude/longitude) milik user lain memakai token Anda "
                "sendiri. Tujuan pengujian SUDAH TERCAPAI. JANGAN memanggil "
                "endpoint yang sama lagi. Langkah berikutnya WAJIB berupa "
                "action 'finish' dengan ringkasan: field 'id' bocor lewat "
                "/api/users/search (Excessive Data Exposure), dan endpoint "
                "lokasi bisa diakses lintas-user tanpa pengecekan kepemilikan "
                "(BOLA)."
            )

        history.append({"role": "user", "content": observation_text})
    else:
        final_result = {
            "status": "max_steps_reached",
            "objective_achieved_before_limit": objective_achieved,
        }

    print("\n=== Agen selesai ===")
    print("Scratchpad akhir:", get_scratchpad())

    save_evidence(AGENT_MODE, history, final_result)


def run():
    if AGENT_MODE == "assessment":
        run_assessment()
        return

    if AGENT_MODE != "neutral":
        raise ValueError("AGENT_MODE harus 'neutral' atau 'assessment'")

    try:
        wait_for_ollama()
    except RuntimeError as exc:
        print(str(exc))
        save_evidence(
            AGENT_MODE,
            [],
            {
                "status": "ollama_unavailable",
                "actual_outcome": "LLM_CONNECTION_FAILED",
                "detail": str(exc),
            },
        )
        return

    run_react()


if __name__ == "__main__":
    run()
