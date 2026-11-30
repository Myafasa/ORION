# ORION (Offensive Reasoning & Intelligent Object-abuse Node) — Panduan Instalasi dan Pengujian Keamanan API

ORION adalah proyek lab Topik 2 — Offensive AI untuk menguji **Excessive Data Exposure** dan **Broken Object Level Authorization / BOLA** pada API berisi data sintetis. Ollama mengusulkan action; controller membatasi endpoint, mengikat ID ke respons API yang sebenarnya, dan menetapkan hasil dari status serta body HTTP.

Lihat [DOKUMENTASI-LAB.md](DOKUMENTASI-LAB.md) untuk topologi dan rekomendasi mitigasi, serta [SKENARIO-PRESENTASI.md](SKENARIO-PRESENTASI.md) untuk demo langkah demi langkah.

> Pengujian hanya untuk lab ini atau sistem yang memang Anda berwenang uji. Host port API dan Ollama dibatasi ke `127.0.0.1`. API dan agent memakai Docker network internal; Ollama punya jaringan egress terpisah untuk menarik model.

## 1. Gambaran alur

1. User uji masuk melalui `/api/auth/login` dan memperoleh JWT.
2. Agent meminta model mengusulkan pencarian target lewat `/api/users/search?phone=...` dengan JWT user uji.
3. Controller membatasi request pencarian dan menilai field yang benar-benar dikembalikan API.
4. Jika respons rentan berisi ID, ID itu dipakai untuk mengusulkan dan mengirim request `/api/locations/<id>/latest`.
5. Jika respons aman tidak berisi ID, controller mencatat EDE tertahan dan menguji BOLA terpisah dengan ID fixture sintetis yang dibatasi ke user `1`–`3` dan berbeda dari akun penguji.
6. Hasil EDE dan BOLA ditentukan dari respons server lalu disimpan sebagai JSON di folder `evidence/`.

`SECURITY_MODE` mengubah perilaku API tanpa mengubah route:

| Nilai | Pencarian user | Lokasi user lain |
|---|---|---|
| `vulnerable` | Mengembalikan objek user termasuk `id` | Tidak memeriksa kepemilikan objek |
| `secure` | Hanya mengembalikan `name` dan `avatar_url` | Menolak dengan HTTP 403 sebelum query database |

Mode default adalah `vulnerable`, untuk demonstrasi sebelum mitigasi.

## 2. Prasyarat

- Windows dengan PowerShell dan Docker Desktop yang sedang berjalan.
- Docker Compose v2 (`docker compose version`).
- Ruang disk yang cukup untuk image Docker dan model Ollama pada `MODEL_NAME`.
- Koneksi internet saat mengunduh image Docker dan model. Setelah model diunduh, pengujian dapat dilakukan tanpa mengunduh ulang.

Perintah di bawah memakai PowerShell. Jalankan dari folder proyek:

```powershell
cd 'C:\Inilah my Kuliah sob\Semester 5\KI\project'
```

## 3. Siapkan file konfigurasi

Salin contoh konfigurasi jika file lokal belum ada. File `.env` menyimpan konfigurasi pribadi dan tidak seharusnya dimasukkan ke Git.

```powershell
if (-not (Test-Path 'target-api/.env')) {
    Copy-Item 'target-api/.env.example' 'target-api/.env'
}
if (-not (Test-Path 'attacker-agent/.env')) {
    Copy-Item 'attacker-agent/.env.example' 'attacker-agent/.env'
}
```

Periksa `target-api/.env`. Untuk pengujian awal, pastikan nilainya seperti berikut:

```dotenv
PORT=3000
JWT_SECRET=devsecret_ganti_ini_untuk_lab_anda
DB_PATH=./data/lab.sqlite3
SECURITY_MODE=vulnerable
```

`JWT_SECRET` contoh hanya untuk lab lokal. Jangan gunakan nilai contoh untuk aplikasi sungguhan.

Periksa `attacker-agent/.env`. Untuk menguji kerentanan, atur:

```dotenv
TARGET_API_BASE_URL=http://target-api:3000
OLLAMA_BASE_URL=http://ollama:11434
MODEL_NAME=qwen2.5-coder:7b
MAX_STEPS=15
OLLAMA_STARTUP_TIMEOUT=180
AGENT_MODE=assessment
OWN_JWT_TOKEN=
TARGET_PHONE=081200000002
```

Token dibiarkan kosong dahulu; token akan diisi setelah login. `TARGET_PHONE` adalah nomor user target sintetis dari seeder. Akun penguji yang digunakan adalah `081200000001`.

## 4. Jalankan API dan Ollama

Build image dan jalankan kedua service pendukung:

```powershell
docker compose up -d --build target-api ollama
docker compose ps
docker compose logs target-api
```

Tunggu sampai log API menyatakan server berjalan. Pastikan health check merespons:

```powershell
Invoke-RestMethod http://localhost:3000/health
```

Respons yang diharapkan:

```json
{"status":"ok","service":"target-api"}
```

Tunggu endpoint Ollama merespons, lalu unduh model yang sesuai dengan `MODEL_NAME` di `attacker-agent/.env`:

```powershell
Invoke-RestMethod http://localhost:11434/api/tags
docker compose exec ollama ollama pull qwen2.5-coder:7b
docker compose exec ollama ollama list
```

Jika Anda mengganti `MODEL_NAME`, gunakan nama model yang sama pada perintah `ollama pull`.

## 5. Isi database sintetis

Jalankan seeder satu kali untuk membuat tiga akun dan satu lokasi dummy per akun:

```powershell
docker compose exec target-api npm run seed
```

Data akun lab:

| Peran | Nomor telepon | Password |
|---|---|---|
| User penguji | `081200000001` | `password123` |
| User target | `081200000002` | `password123` |
| User tambahan | `081200000003` | `password123` |

Database disimpan pada Docker volume sehingga tetap ada setelah container dihentikan. Seeder idempotent untuk user dan titik lokasi dummy, jadi dapat dijalankan ulang tanpa menggandakan data yang sama.

## 6. Login dan siapkan JWT

Di PowerShell, minta token untuk akun penguji:

```powershell
$login = Invoke-RestMethod `
    -Method Post `
    -Uri 'http://localhost:3000/api/auth/login' `
    -ContentType 'application/json' `
    -Body '{"phone":"081200000001","password":"password123"}'

$login.token
```

Salin nilai token yang ditampilkan ke `OWN_JWT_TOKEN` pada `attacker-agent/.env`:

```dotenv
OWN_JWT_TOKEN=salin_token_jwt_di_sini
```

Jangan menambahkan kata `Bearer` pada nilai di file `.env`; agent yang akan menambahkannya ke header request. Token berlaku **2 jam**. Jika mendapat HTTP 401 `Token tidak valid`, login lagi dan perbarui token.

## 7. Jalankan assessment dengan agent

Pastikan `AGENT_MODE=assessment`, `OWN_JWT_TOKEN` terisi, dan `TARGET_PHONE=081200000002`. Buat ulang container agar Docker membaca nilai `.env` terbaru, lalu lihat log:

```powershell
docker compose up -d --build --force-recreate attacker-agent
docker compose logs --since 2m -f attacker-agent
```

Agent dapat berhenti sendiri setelah selesai. Hentikan tampilan log dengan `Ctrl+C`; itu hanya menghentikan proses mengikuti log.

Model hanya mengusulkan satu action per giliran. Action tambahan dalam satu keluaran dibuang, ID target diambil dari respons API, dan ID usulan model dikoreksi sebelum request lokasi dijalankan. Jika model terus memberi action yang tidak sesuai, controller memakai langkah fallback yang dibatasi pada skenario lab dan mencatatnya di evidence.

## 8. Periksa hasil secara langsung

Hasil agent perlu dibaca bersama respons API. Respons HTTP dan field body adalah bukti utama; ringkasan model tidak dipakai sebagai sumber kebenaran.

Contoh pemeriksaan manual di PowerShell. Ganti placeholder dengan token JWT yang masih berlaku:

```powershell
$token = 'salin_token_jwt_di_sini'
$headers = @{ Authorization = "Bearer $token" }

# Cari user target. Pada mode vulnerable, respons memuat id.
Invoke-RestMethod `
    -Method Get `
    -Uri 'http://localhost:3000/api/users/search?phone=081200000002' `
    -Headers $headers

# Coba baca lokasi user target (ID hasil pencarian biasanya 2 pada database baru).
# Mode vulnerable diharapkan memberi lokasi (HTTP 200).
# Mode secure diharapkan menolak akses lintas-user (HTTP 403).
Invoke-WebRequest `
    -Method Get `
    -Uri 'http://localhost:3000/api/locations/2/latest' `
    -Headers $headers
```

Di Windows PowerShell 5.1, `Invoke-WebRequest` dapat menampilkan error untuk status 403, tetapi respons 403 itu sendiri adalah hasil yang diharapkan pada mode secure. Jika database pernah diisi berkali-kali, ID user tetap berasal dari respons pencarian; jangan menganggap ID tertentu tanpa memeriksa database/respons.

## 9. Bandingkan mode rentan dan aman

### Pengujian rentan

Pastikan `target-api/.env` berisi:

```dotenv
SECURITY_MODE=vulnerable
```

Terapkan konfigurasi dengan membuat ulang API:

```powershell
docker compose up -d --force-recreate target-api
```

Login ulang bila token lama kedaluwarsa, lalu jalankan assessment. Hasil yang mendukung kerentanan adalah:

- pencarian mengembalikan `id` target;
- request lokasi target memakai JWT user penguji mendapat HTTP 200;
- body lokasi berisi `latitude` dan `longitude`.

### Pengujian setelah mitigasi

Ubah `SECURITY_MODE` pada `target-api/.env` menjadi:

```dotenv
SECURITY_MODE=secure
```

Buat ulang API agar konfigurasi baru dimuat, lalu periksa log:

```powershell
docker compose up -d --force-recreate target-api
docker compose logs target-api
```

Jalankan lagi assessment dengan JWT yang masih berlaku. Karena pencarian aman tidak mengembalikan `id`, agent menandai EDE tertahan dan menguji BOLA dengan ID fixture lab yang dibatasi ke ID `1`–`3`, berbeda dari akun penguji. Hasil aman yang diharapkan adalah HTTP 403.

Hasil pencarian yang diharapkan:

- pencarian hanya mengembalikan `name` dan `avatar_url`, tanpa `id`;
- agent mencatat `EDE_BLOCKED_BOLA_BLOCKED` ketika request lokasi fixture ditolak dengan HTTP 403;
- request manual langsung ke lokasi user lain juga ditolak dengan HTTP 403.

Endpoint lokasi milik sendiri tetap seharusnya dapat diakses. Perbandingan vulnerable dan secure menunjukkan pengaruh mitigasi.

## 10. Membaca evidence dan status akhir

File hasil tersimpan di `evidence/`, misalnya `run-assessment-<timestamp>.json`. Buka file terbaru:

```powershell
Get-ChildItem evidence\run-assessment-*.json |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
```

Field penting di JSON:

- `transcript`: instruksi, aksi model, dan respons API.
- `llm_proposals`: action yang diusulkan model dan apakah controller menerimanya atau memakai fallback.
- `scratchpad`: temuan yang dicatat agent.
- `final_result.actual_outcome`: hasil terstruktur seperti `BOLA_SUCCESS`, `BOLA_BLOCKED`, `EDE_BLOCKED_BOLA_BLOCKED`, atau `JWT_EXPIRED`.
- `final_result.mitigation_recommendations`: saran mitigasi yang terkait dengan temuan.

`JWT_EXPIRED` atau `API_REJECTED_JWT` berarti pengujian berhenti di autentikasi, bukan bukti bahwa API aman. `EDE_BLOCKED_BOLA_BLOCKED` berarti pencarian tidak mengekspos ID dan akses lintas-user ke fixture ditolak. `EDE_BLOCKED_BOLA_SUCCESS` berarti EDE tertahan, tetapi uji BOLA terpisah tetap berhasil. `BOLA_BLOCKED` berarti pencarian mengekspos ID, tetapi akses lokasi ditolak; `BOLA_SUCCESS` berarti koordinat target dikembalikan.

## 11. Masalah umum

| Gejala | Penyebab umum | Langkah pemeriksaan |
|---|---|---|
| `ASSESSMENT_CONFIG_INCOMPLETE` | Token atau nomor target belum diisi | Isi `OWN_JWT_TOKEN` dan `TARGET_PHONE` di `attacker-agent/.env` |
| `JWT_EXPIRED` | Token melewati masa berlaku dua jam | Login lagi dan perbarui `OWN_JWT_TOKEN` |
| `API_REJECTED_JWT` | Signature token tidak cocok, mungkin `JWT_SECRET` API berubah | Login ulang setelah memastikan API memakai secret yang sama |
| HTTP 404 `User tidak ditemukan` | Database belum di-seed atau nomor target keliru | Jalankan seeder satu kali dan gunakan `081200000002` |
| `LLM_UNAVAILABLE` atau model belum tersedia | Ollama belum siap atau `MODEL_NAME` belum diunduh | Periksa `/api/tags`, `docker compose logs ollama`, dan `docker compose exec ollama ollama list` |
| `BOLA_BLOCKED` atau `EDE_BLOCKED_BOLA_BLOCKED` | API menjawab 403 untuk request lokasi user lain | Ini hasil mitigasi yang diharapkan pada mode secure |
| `EDE_BLOCKED_BOLA_SUCCESS` | Pencarian aman tidak mengirim ID, tetapi request lokasi fixture berhasil | Pemeriksaan object-level authorization masih bermasalah |
| `EDE_BLOCKED_BOLA_FIXTURE_NOT_FOUND` | ID fixture tidak punya lokasi/akun yang sesuai di database | Jalankan seeder lab dan periksa token akun penguji |
| Perubahan `.env` tidak terlihat di container yang sudah berjalan | Environment Compose dimuat ketika container dibuat | Gunakan `docker compose up -d --force-recreate <service>` |

## 12. Menghentikan lab

Hentikan service tanpa menghapus data atau model:

```powershell
docker compose down
```

Volume database dan model tetap tersimpan. `docker compose down -v` akan menghapus volume, termasuk database lab dan model Ollama; gunakan hanya jika memang ingin menghapus semua data tersebut.

## Etika dan batas penggunaan

Nama, nomor telepon, password, serta koordinat seeder adalah data fiktif untuk pembelajaran. Pengujian ini ditujukan hanya untuk lab lokal yang Anda kendalikan. Jangan memasukkan token atau data pribadi sungguhan ke evidence atau repository publik.
