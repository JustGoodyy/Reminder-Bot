# Si Reminder dengan pytubefix

Versi percobaan ini menjalankan pencarian katalog, pengambilan audio YouTube, dan koneksi Discord Voice pada satu server Python. Perintah musiknya adalah `/source`, `/cari`, `/tes_suara`, dan `/stop`. Kartu notifikasi voice, tombol Join, dan formulir Tunda tetap tersedia.

## Pasang di ACLClouds

1. Gunakan server **My bot** dengan runtime Python 3.12. ACLClouds menyertakan FFmpeg di hosting botnya. Paket gratis pada panelmu perlu diperpanjang setiap empat hari. Catat tanggal yang ditampilkan panel. [Panduan ACLClouds](https://aclclouds.com/en/blog/host-discord-bot-free-tutorial)
2. Pastikan kamu memiliki salinan versi Lavalink dari server, terutama `bot.py`, `lavalink_voice.py`, dan `requirements.txt`. Klik **Console → Stop** untuk menghentikan bot Python sebelum mengganti berkas. Jika laptop juga menjalankan bot dengan token yang sama, hentikan dengan Ctrl+C. Deployment Lavalink di Bot-Hosting bisa disimpan untuk kembali ke versi sebelumnya.
3. Di **Files**, unggah **bot.py**, **youtube_audio.py**, dan **requirements.txt** dari folder versi pytubefix ke folder yang sama dengan entry file. Timpa bot.py dan requirements.txt setelah memastikan backup tersedia. Folder .venv dari laptop hanya untuk penggunaan lokal.
4. Di **Environment** atau kolom variabel di **Startup**, pertahankan `DISCORD_TOKEN`, `GUILD_ID`, dan `YOUTUBE_API_KEY` yang sudah berfungsi. Untuk notifikasi, isi minimal salah satu dari `USER_IDS` atau `ROLE_IDS`. Isi `ROOM_IDS` untuk membatasi room yang dipantau. Setiap daftar menggunakan ID angka dipisahkan koma. Untuk pencarian Spotify isi juga `SPOTIFY_CLIENT_ID` dan `SPOTIFY_CLIENT_SECRET`. Versi ini mengabaikan variabel Lavalink lama. Simpan token dan secret di panel atau berkas privat bot.env.
5. Di **Startup**, gunakan `python -u bot.py`. Klik **Start** dan buka **Console**. Tunggu pesan `Pemutar musik: pytubefix + FFmpeg.` setelah bot tersambung ke server Discord. Jika panel belum memasang dependensi, gunakan mekanisme instalasi requirements milik panel. Jika tersedia shell Python pada deployment tersebut, jalankan `python -m pip install -r requirements.txt` lalu mulai ulang bot.
6. Masuk ke voice room, ketik `/tes_suara` dan dengarkan nada selama lima detik. Setelah selesai, gunakan `/source` → **YouTube** (default), lalu `/cari` dengan judul. Pilih tombol **Pilih Lagu** yang nomornya sama dengan kartu. Tunggu persiapan audio. Saat pemutaran dimulai, pilihan menghilang dan status menampilkan judul. Gunakan `/stop` dari room itu untuk menguji penghentian.
7. Untuk menguji Spotify, pilih `/source` → **Spotify**, cari judul, pilih lagu Spotify, lalu pilih versi rekamannya dari daftar YouTube. Spotify menyediakan katalog dan gambar album. Audio untuk voice berasal dari versi YouTube yang kamu pilih.
8. Untuk kembali ke Lavalink, hentikan bot, pulihkan tiga file di langkah 2 dan environment lamanya, pastikan node Lavalink berjalan, lalu nyalakan bot Python lagi.

## Uji lokal di Windows

Dari folder versi ini, gunakan PowerShell. Gunakan Python 3.12 atau 3.13 dan FFmpeg yang tersedia di PATH.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example bot.env
notepad bot.env
ffmpeg -version
.\.venv\Scripts\python.exe -u bot.py
```

Jika kamu memakai Python 3.13, gunakan `py -3.13` di baris pertama. Isi bot.env dengan pengaturan botmu atau pakai environment sistem. Jalankan hanya satu bot yang memakai token Discord itu pada satu waktu.

## Membaca hasil tes

- **Nada tes terdengar, lagu gagal dengan pesan verifikasi atau HTTP 403/429.** Discord Voice dan FFmpeg bekerja untuk nada uji. Permintaan ke YouTube ditolak dari koneksi percobaan ini. Mengganti pustaka tidak menjamin YouTube akan menerima permintaan dari hosting.
- **Tidak ada hasil pencarian atau pencarian gagal.** Periksa kunci katalog yang dipilih, kuota, dan status HTTP di Console. Pencarian YouTube memakai YouTube Data API v3. Menemukan judul di katalog dan memperoleh audio adalah dua permintaan terpisah.
- **Audio terlalu besar atau terlalu lama disiapkan.** Versi ini mencoba menyiapkan satu trek dalam 90 detik dengan batas 48 MiB per lagu. Coba dahulu video pendek yang memang boleh diputar bersama. Bot membersihkan berkas sementara setelah diputar, gagal, atau dibatalkan.
- **Tidak terdengar nada uji.** Periksa izin View Channel, Connect, dan Speak untuk Si Reminder, server mute, serta log FFmpeg dan DAVE.
- **Proses tiba-tiba berhenti saat menyiapkan lagu.** Periksa penggunaan RAM dan disk pada panel. Angka paket gratis hanya kapasitas yang tersedia, bukan jaminan bahwa semua video dapat diproses.

[Paket pytubefix yang dipakai](https://pypi.org/project/pytubefix/11.2.2/) · [Hosting bot Python Bot-Hosting](https://bot-hosting.net/discord-bot-hosting)
