# Dokumentasi Lingkungan Lab dan Skenario Keamanan ORION

Dokumen ini menjelaskan lingkungan pengujian, target, skenario serangan, bukti yang tersedia, dan rekomendasi mitigasi. Proyek ini mengambil **Topik 2 — Offensive AI** dari ketentuan Final Project Keamanan Informasi.

## Batas dan etika pengujian

- Pengujian hanya ditujukan ke API milik lab ini.
- Nama, nomor telepon, password, dan koordinat di database adalah data sintetis.
- API dan attacker-agent berjalan pada jaringan Docker internal; API tidak dipublikasikan ke host. Pemeriksaan manual API dilakukan dengan `docker compose exec`, sedangkan agent memakai nama service `target-api`.
- Hanya Ollama yang dipublikasikan ke host, pada `127.0.0.1:11434`.
- Ollama memiliki jaringan terpisah yang dapat mengakses internet untuk mengunduh model. API dan attacker-agent tidak berada pada jaringan egress tersebut.
- Jangan gunakan token, data pribadi, atau teknik ini terhadap sistem yang tidak mendapat izin.

## Topologi

```mermaid
flowchart LR
    Host["Host penguji"]
    Internet["Internet: unduh model"]
    subgraph Lab["Docker lab-network — internal"]
        Agent["attacker-agent\nPython + LLM-guided controller"]
        API["target-api\nNode.js + Express"]
        Ollama["ollama\nLLM lokal"]
        DB[("SQLite\nDocker volume target-db-data")]
        Evidence[("evidence/\nJSON logs")]
        Agent -->|"HTTP target API"| API
        Agent -->|"Ollama chat API"| Ollama
        API --> DB
        Agent --> Evidence
    end
    Host -->|"127.0.0.1:11434"| Ollama
    Ollama -->|"model pull melalui model-download network"| Internet
```

`docker-compose.yml` adalah definisi topologi yang dapat dijalankan. `lab-network` memakai `internal: true`; jaringan `model-download` hanya ditempelkan ke service Ollama. API tidak dapat diakses melalui `http://localhost:3000`; gunakan `docker compose exec` untuk pemeriksaan manual dari host. SQLite disimpan pada volume Docker agar data bertahan saat container berhenti. Folder `evidence/` dipasang dari host agar log dapat diperiksa setelah agent selesai.

| Komponen | Fungsi | Akses |
|---|---|---|
| `target-api` | API Express untuk autentikasi, pencarian user, dan lokasi | Jaringan lab dari agent; pemeriksaan manual melalui `docker compose exec`, tanpa port host |
| `attacker-agent` | Meminta model memilih langkah, memvalidasi usulan, mengirim request yang diizinkan, dan merekam hasil | Jaringan lab; tidak memiliki jaringan egress |
| `ollama` | Menyediakan model lokal untuk usulan action | Host lokal di `127.0.0.1:11434`; jaringan lab; jaringan egress terpisah untuk model pull |
| SQLite | Menyimpan akun dan lokasi dummy | Volume `target-db-data`, hanya dipakai API |
| Evidence | Menyimpan transcript dan hasil teknis per run | Folder host `evidence/` |

## Target dan akun dummy

| Peran | Nomor | Password | ID pada database baru |
|---|---|---|---:|
| Akun penguji | `081200000001` | `password123` | 1 |
| User target | `081200000002` | `password123` | 2 |
| User tambahan | `081200000003` | `password123` | 3 |

Endpoint yang menjadi target:

| Endpoint | Kegunaan | Mode rentan | Mode aman |
|---|---|---|---|
| `POST /api/auth/login` | Memperoleh JWT akun penguji | Mengeluarkan token JWT berlaku 2 jam | Sama |
| `GET /api/users/search?phone=...` | Menemukan profil user target | Mengembalikan objek yang mengandung `id`, nomor telepon, dan waktu pembuatan | Hanya mengembalikan `name` dan `avatar_url` |
| `GET /api/locations/:userId/latest` | Membaca lokasi terbaru user | Tidak memeriksa pemilik objek | Menolak ID user lain dengan HTTP 403 sebelum query |
| `GET /api/users/me` | Contoh endpoint profil sendiri | Objek dipilih dari identitas token | Objek dipilih dari identitas token |
| `GET /api/locations/me/latest` | Contoh endpoint lokasi sendiri | Objek dipilih dari identitas token | Objek dipilih dari identitas token |

Mode dikendalikan oleh `SECURITY_MODE` di `target-api/.env`. Nilai yang diterima adalah `vulnerable` dan `secure`; server berhenti jika nilainya tidak dikenal.

## Skenario serangan

Pengujian memakai token user ID 1 untuk mencari user ID 2, lalu mencoba membaca lokasi ID 2 menggunakan token yang sama.

1. Agent meminta model mengusulkan `GET /api/users/search` dengan nomor target.
2. Controller membatasi usulan ke endpoint tersebut, memasang JWT dari environment, dan mengirim request.
3. Jika respons memuat ID integer, controller menjadikannya sumber ID target. Jika ID tidak dikembalikan, EDE dicatat tertahan; controller memilih ID fixture 1–3 yang berbeda dari akun penguji agar BOLA tetap dapat diuji terpisah.
4. Agent meminta model mengusulkan request lokasi. Controller hanya mengizinkan endpoint lokasi target dan mengganti ID usulan dengan ID yang benar-benar diterima dari API, atau ID fixture terbatas pada pemeriksaan BOLA terpisah.
5. Hasil teknis ditetapkan dari status HTTP dan body respons, bukan ringkasan model.

### Hasil yang berarti

| Hasil teknis | Interpretasi |
|---|---|
| Pencarian HTTP 200 mengandung `id` | Excessive Data Exposure terkonfirmasi pada endpoint pencarian |
| Lokasi HTTP 200 mengandung `latitude` dan `longitude` user target | BOLA berhasil pada pengujian ini |
| Lokasi HTTP 403 | Pemeriksaan object-level access menolak user lain |
| Pencarian HTTP 200 tanpa `id` | EDE tertahan; controller lanjut menguji BOLA secara terpisah memakai ID fixture lab yang dibatasi |
| `EDE_BLOCKED_BOLA_BLOCKED` | Pencarian tidak mengekspos ID dan endpoint lokasi menolak akses ke fixture user lain |
| `EDE_BLOCKED_BOLA_SUCCESS` | Pencarian tidak mengekspos ID, tetapi endpoint lokasi masih mengizinkan akses lintas-user |
| HTTP 401 | Autentikasi gagal; hasil ini bukan bukti API aman ataupun rentan |
| Ollama tidak siap atau model tidak tersedia | Pengujian agent belum berjalan; perbaiki service/model dan ulangi |

## Bukti yang tersedia

Folder `evidence/` berisi transcript JSON. Pada saat dokumentasi ini ditulis:

- `run-assessment-20261129-143340.json` dan `run-assessment-20261129-143654.json` mencatat pencarian yang mengekspos ID 2 dan request lokasi yang mendapat HTTP 200 dengan koordinat. Keduanya menunjukkan EDE dan BOLA berhasil pada mode rentan.
- `run-assessment-20261129-143937.json` mencatat respons pencarian tanpa ID dan `ID_NOT_EXPOSED_BOLA_NOT_TESTED`, sesuai perilaku versi controller lama pada rantai pencarian.

**Catatan versi:** file bukti tersebut mencatat `assessment_engine: deterministic_http_controller`. Kode agent saat ini memakai `llm_guided_guarded`, sehingga bukti 29 November adalah hasil versi controller sebelumnya. Jalankan ulang assessment dari kode terkini dan simpan log baru sebelum memakai evidence itu sebagai bukti bahwa versi terkini berhasil. JSON evidence baru juga mencatat usulan LLM, koreksi controller, status respons, dan hasil teknis; JWT disamarkan.

## Rekomendasi mitigasi

### 1. Excessive Data Exposure pada pencarian user

**Risiko:** endpoint mengirim `id`, nomor telepon, dan `created_at` meskipun fungsi pencarian hanya perlu menampilkan profil ringkas. ID juga dapat menjadi petunjuk untuk serangan lanjutan.

**Rekomendasi:** bentuk respons dengan DTO/allowlist sesuai kebutuhan fitur, misalnya `{ name, avatar_url }`. Hindari mengirim ID internal atau properti lain yang tidak diperlukan. Mitigasi ini sudah tersedia pada `SECURITY_MODE=secure` di `target-api/src/routes/users.js`.

### 2. BOLA pada endpoint lokasi

**Risiko:** token valid hanya membuktikan identitas pemanggil, bukan hak atas ID user di URL. Tanpa pemeriksaan kepemilikan, pengguna dapat mengganti `:userId` dan mengambil lokasi user lain.

**Rekomendasi:** lakukan object-level access check sebelum query. Untuk aplikasi ini, tolak jika `req.user.id !== Number(req.params.userId)`; alternatifnya, batasi query berdasarkan ID pemilik dari token. Mitigasi 403 sebelum query sudah tersedia pada `target-api/src/routes/locations.js` saat `SECURITY_MODE=secure`.

## Cara mengulang pengujian

Gunakan [README.md](README.md) untuk setup lengkap dan [SKENARIO-PRESENTASI.md](SKENARIO-PRESENTASI.md) untuk command demo. Setelah mengubah `SECURITY_MODE`, buat ulang API; setelah memperbarui token atau konfigurasi agent, buat ulang attacker-agent. Jalankan Ollama sampai model yang dikonfigurasi muncul di `ollama list`.
