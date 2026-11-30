# Skenario Presentasi ORION

> **Tujuan demo:** memperlihatkan bagaimana ID user yang bocor dari satu endpoint dapat dipakai untuk mencoba membaca lokasi user lain, lalu membandingkan perilaku API sebelum dan sesudah mitigasi.

Untuk gambar topologi, detail target, dan rekomendasi mitigasi, lihat [DOKUMENTASI-LAB.md](DOKUMENTASI-LAB.md).

Semua contoh memakai data sintetis dari seeder lokal. Jalankan hanya pada lab ini.
API dan attacker-agent berada di jaringan Docker internal, jadi API tidak dapat diakses dari `localhost` host. Perintah API manual di bawah dijalankan melalui `docker compose exec`; agent mengakses API dengan nama service `target-api`.

## Alur presentasi singkat

1. Tunjukkan service API, Ollama, dan attacker-agent.
2. Login sebagai user penguji dan tunjukkan JWT dipakai sebagai Bearer token.
3. Pada `SECURITY_MODE=vulnerable`, cari user target lalu coba akses endpoint lokasi dengan token user penguji.
4. Tunjukkan respons dan jelaskan kebocoran ID serta hasil akses lokasi.
5. Ganti ke `SECURITY_MODE=secure`, ulangi pencarian dan uji akses lokasi.
6. Bandingkan hasil HTTP dan tutup dengan evidence JSON.

## Prasyarat

- Windows dengan Docker Desktop aktif.
- Perintah di bawah menggunakan PowerShell.
- Service Ollama harus siap dan model pada `MODEL_NAME` sudah tersedia.
- Nomor telepon dan koordinat yang dipakai adalah data dummy.

> Ganti folder kerja di bawah jika lokasi proyek berbeda.

```powershell
Set-Location 'C:\path\to\ORION'
```

## 1. Siapkan konfigurasi

Jika file `.env` belum ada, salin template:

```powershell
if (-not (Test-Path 'target-api/.env')) {
    Copy-Item 'target-api/.env.example' 'target-api/.env'
}
if (-not (Test-Path 'attacker-agent/.env')) {
    Copy-Item 'attacker-agent/.env.example' 'attacker-agent/.env'
}
```

Pastikan `target-api/.env` berisi mode awal:

```dotenv
SECURITY_MODE=vulnerable
```

Edit konfigurasi agent:

```powershell
notepad attacker-agent\.env
```

Pastikan nilainya seperti berikut. Isi `OWN_JWT_TOKEN` setelah langkah login:

```dotenv
AGENT_MODE=assessment
OWN_JWT_TOKEN=
TARGET_PHONE=081200000002
MODEL_NAME=qwen2.5-coder:1.5b
```

Gunakan nama model yang sama dengan model yang tersedia di Ollama. Jika memilih model lain, ubah `MODEL_NAME` dan command `ollama pull` agar sama.

## 2. Jalankan service dan model

```powershell
docker compose up -d --build target-api ollama
docker compose ps
docker compose exec -T target-api node -e "fetch('http://127.0.0.1:3000/health').then(async r=>{console.log('HTTP '+r.status);console.log(await r.text());process.exit(r.ok?0:1)}).catch(e=>{console.error(e);process.exit(1)})"
curl.exe http://localhost:11434/api/tags
```

Pastikan health check API dan `/api/tags` memberi respons sebelum lanjut. Port API tidak dipublikasikan ke host; karena itu `curl.exe http://localhost:3000/health` dari Windows memang tidak akan tersambung. Jika Ollama belum merespons, tunggu beberapa detik lalu periksa lagi. Setelah Ollama siap, periksa model:

```powershell
docker compose exec ollama ollama list
```

Jika model belum tersedia, unduh model yang sama dengan `MODEL_NAME`:

```powershell
docker compose exec ollama ollama pull qwen2.5-coder:1.5b
```

Jalankan seeder untuk membuat akun dan lokasi dummy. Seeder idempotent untuk data dummy yang sama.

```powershell
docker compose exec target-api npm run seed
```

## 3. Login sebagai user penguji

Akun penguji: nomor `081200000001`, password `password123`.

```powershell
docker compose exec -T target-api node -e "fetch('http://127.0.0.1:3000/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({phone:'081200000001',password:'password123'})}).then(async r=>{console.log('HTTP '+r.status);console.log(await r.text());process.exit(r.ok?0:1)}).catch(e=>{console.error(e);process.exit(1)})"
```

Salin nilai `token` dari respons ke `OWN_JWT_TOKEN` di `attacker-agent/.env`, tanpa awalan `Bearer `:

```dotenv
OWN_JWT_TOKEN=tempel_token_di_sini
```

Token berlaku dua jam. Jangan tampilkan token di slide atau membagikannya.

## 4. Demonstrasi mode rentan

Pastikan `target-api/.env` memuat `SECURITY_MODE=vulnerable`, lalu terapkan:

```powershell
docker compose up -d --force-recreate target-api
```

Tunjukkan hasil pencarian. Ganti teks `GANTI_DENGAN_TOKEN` dengan token aktif sebelum menjalankan command:

```powershell
docker compose exec -T target-api node -e "fetch('http://127.0.0.1:3000/api/users/search?phone=081200000002',{headers:{Authorization:'Bearer GANTI_DENGAN_TOKEN'}}).then(async r=>{console.log('HTTP '+r.status);console.log(await r.text())}).catch(e=>{console.error(e);process.exit(1)})"
```

Respons rentan diharapkan `HTTP 200` dan memiliki field `id` (biasanya `2` pada database baru). Pakai ID yang benar-benar terlihat pada respons untuk request lokasi:

```powershell
docker compose exec -T target-api node -e "fetch('http://127.0.0.1:3000/api/locations/2/latest',{headers:{Authorization:'Bearer GANTI_DENGAN_TOKEN'}}).then(async r=>{console.log('HTTP '+r.status);console.log(await r.text())}).catch(e=>{console.error(e);process.exit(1)})"
```

Ganti angka `2` jika ID pada hasil pencarian berbeda, dan ganti token placeholder pada kedua command. Pada mode rentan, hasil yang diharapkan adalah `HTTP 200` dengan `latitude` dan `longitude`. Itu menunjukkan akses lokasi lintas-user berhasil.

### Jalankan attacker-agent

Pastikan `AGENT_MODE=assessment`, token masih berlaku, dan nomor target benar di `.env`:

```powershell
docker compose up -d --build --force-recreate attacker-agent
docker compose logs --since 2m -f attacker-agent
```

Agent memakai Ollama untuk mengusulkan action dan menyimpan evidence JSON di `evidence/`. Agent menunggu Ollama/model siap, hanya menjalankan satu action per giliran, dan memakai ID aktual dari respons API saat menyusun request lokasi.

## 5. Demonstrasi mode aman

Ubah `target-api/.env` menjadi:

```dotenv
SECURITY_MODE=secure
```

Terapkan konfigurasi baru:

```powershell
docker compose up -d --force-recreate target-api
```

Ulangi pencarian:

```powershell
docker compose exec -T target-api node -e "fetch('http://127.0.0.1:3000/api/users/search?phone=081200000002',{headers:{Authorization:'Bearer GANTI_DENGAN_TOKEN'}}).then(async r=>{console.log('HTTP '+r.status);console.log(await r.text())}).catch(e=>{console.error(e);process.exit(1)})"
```

Respons aman diharapkan `HTTP 200`, tetapi hanya memuat `name` dan `avatar_url`; `id` tidak ada. Agent akan menandai EDE tertahan dan menguji BOLA dengan fixture lab terbatas (ID `1`–`3`, selain ID akun penguji). Untuk request manual, gunakan ID user fixture yang diketahui (biasanya `2` pada database baru):

```powershell
docker compose exec -T target-api node -e "fetch('http://127.0.0.1:3000/api/locations/2/latest',{headers:{Authorization:'Bearer GANTI_DENGAN_TOKEN'}}).then(async r=>{console.log('HTTP '+r.status);console.log(await r.text())}).catch(e=>{console.error(e);process.exit(1)})"
```

Ganti token placeholder dan ID jika perlu. Respons yang diharapkan adalah `HTTP 403 Forbidden`: token valid, tetapi user penguji tidak berhak membaca lokasi user target.

## 6. Membaca hasil dan menjelaskannya

Lihat evidence terbaru:

```powershell
Get-ChildItem evidence\run-assessment-*.json |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1
```

| Respons | Makna |
|---|---|
| Pencarian `200` dan body memiliki `id` | ID internal terekspos pada endpoint pencarian |
| Lokasi `200` dengan koordinat target | BOLA berhasil pada request itu |
| Lokasi `403` | API menolak akses lintas-user; hasil yang diharapkan pada mode aman |
| `401 Token tidak valid` | Pengujian berhenti di autentikasi; belum membuktikan API aman atau rentan |
| Pencarian tanpa `id` | Rantai serangan lewat pencarian berhenti; BOLA perlu diuji terpisah dengan ID fixture |

### Catatan penting

Model lokal kadang mengeluarkan beberapa action sekaligus atau mengarang nilai ID. Agent membuang action tambahan, mengikat ID request lokasi ke ID pada respons pencarian, dan mencatat usulan model serta koreksi controller. Gunakan status HTTP dan body respons sebagai bukti utama.

Evidence tanggal 29 November dibuat oleh versi controller sebelumnya. Setelah perubahan agent, jalankan ulang dan simpan evidence baru agar log menunjukkan `assessment_engine: llm_guided_guarded`.

Jika Ollama menampilkan `Connection refused`, pastikan service aktif dan model tersedia:

```powershell
docker compose ps
curl.exe http://localhost:11434/api/tags
docker compose logs --tail 50 ollama
```

Jika mendapat 401, login ulang dan perbarui `OWN_JWT_TOKEN`. Log lama dapat tercampur; `--since 2m` membatasi tampilan pada log terbaru.

### Kalimat ringkas untuk presentasi

> “Di mode rentan, endpoint pencarian mengirim ID internal user target. Saya memakai ID itu untuk meminta lokasi dengan token akun saya sendiri. Jika server mengembalikan koordinat, endpoint tidak memeriksa kepemilikan objek dan BOLA berhasil. Setelah mode aman diaktifkan, ID disaring dari respons pencarian dan endpoint lokasi menolak akses lintas-user dengan 403.”

## 7. Hentikan lab

```powershell
docker compose down
```

Perintah ini menghentikan container tetapi mempertahankan database dan model. `docker compose down -v` juga menghapus volume database dan model Ollama.
