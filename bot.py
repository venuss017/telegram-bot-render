# ==============================================================================
#                        IMPORT SEMUA LIBRARY YANG DIBUTUHKAN
# ==============================================================================
import logging                 # Untuk mencatat log (aktivitas bot)
import time                     # Untuk jeda waktu (sleep)
import yfinance as yf           # Untuk mengambil data saham dari Yahoo Finance
import pandas as pd             # Untuk mengolah data dalam bentuk tabel
import pandas_ta as ta          # Untuk menghitung indikator teknikal
from telegram import Update      # Objek untuk menerima update dari Telegram
from telegram.ext import Application, CommandHandler, CallbackContext # Komponen inti bot
import threading                # Untuk menjalankan proses di background
import pytz                     # Untuk menangani zona waktu
from datetime import datetime   # Untuk mendapatkan waktu saat ini
import os
from dotenv import load_dotenv   # Library untuk membaca file .env

# ==============================================================================
#                        MEMUAT VARIABEL DARI FILE .env
# ==============================================================================
# Fungsi ini akan mencari file .env dan memuat semua variabel di dalamnya
load_dotenv()

# Ambil variabel dari lingkungan (file .env)
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID_ANDA = os.getenv("CHAT_ID_ANDA")

# ==============================================================================
#                                  KONFIGURASI
# ==============================================================================
# Mengatur format log agar lebih mudah dibaca
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', 
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# --- PARAMETER SCALPING (BISA DISESUAIKAN) ---
SCALPING_TIMEFRAME = "5m"              # Interval data: 5 menit
TAKE_PROFIT_PERCENT = 0.015            # Target Profit: 1.5%
STOP_LOSS_PERCENT = 0.010              # Stop Loss: 1.0%
CHECK_INTERVAL_SECONDS = 60             # Cek saham setiap 60 detik

# ==============================================================================
#                               VARIABEL GLOBAL
# ==============================================================================
# Dictionary untuk menyimpan sinyal terakhir agar tidak spam notifikasi
last_signals = {} 
# Daftar saham yang akan dipantau (bisa diubah lewat Telegram)
WATCHLIST = [
    "BBCA", "BBRI", "BMRI", "BBNI", "TLKM", "INDF", "UNVR", "ASII",
    "KLBF", "ITMG", "ADRO", "ANTM", "SMGR", "PGAS", "JPFA", "EXCL"
]

# ==============================================================================
#                           FUNGSI-FUNGSI UTAMA
# ==============================================================================

def is_market_open():
    """
    Mengecek apakah saat ini adalah jam perdagangan Bursa Efek Indonesia.
    Return: True jika jam kerja, False jika libur.
    """
    jakarta_tz = pytz.timezone('Asia/Jakarta')
    now_in_jakarta = datetime.now(jakarta_tz)

    # 0=Senin, 6=Minggu. Hari kerja adalah Senin-Jumat (0-4)
    is_weekday = now_in_jakarta.weekday() < 5
    
    # Jam perdagangan BEI: 09:00 - 16:00 WIB
    is_trading_hours = 9 <= now_in_jakarta.hour < 16

    return is_weekday and is_trading_hours

def analyze_for_scalping(ticker_symbol):
    """
    Menganalisis satu saham untuk mencari sinyal beli scalping.
    Return: Dictionary berisi data sinyal jika ditemukan, atau None jika tidak ada sinyal.
    """
    try:
        stock = yf.Ticker(ticker_symbol + ".JK")
        # Ambil data 2 hari terakhir dengan interval 5 menit untuk memastikan data cukup
        data = stock.history(period="2d", interval=SCALPING_TIMEFRAME)
        
        # Jika data kosong atau kurang dari 20 bar (untuk perhitungan BB), batalkan
        if data.empty or len(data) < 20:
            return None

        # Hitung indikator Bollinger Bands dan RSI
        data.ta.bbands(length=20, std=2, append=True)
        data.ta.rsi(length=14, append=True)

        latest = data.iloc[-1]  # Data candlestick terakhir
        prev = data.iloc[-2]    # Data candlestick sebelumnya
        
        # Pastikan kolom yang dibutuhkan ada
        required_cols = ['Close', 'BBU_20_2.0', 'BBL_20_2.0', 'RSI_14']
        if not all(col in latest.index for col in required_cols):
            return None

        current_price = latest['Close']
        bb_upper = latest['BBU_20_2.0']
        rsi = latest['RSI_14']

        # LOGIKA SINYAL BELI:
        # 1. Harga sebelumnya di bawah/atasi Upper Band, harga sekarang menembus ke atas (Breakout)
        # 2. RSI menunjukkan momentum kuat tapi belum terlalu panas (antara 50 dan 80)
        if prev['Close'] <= bb_upper and current_price > bb_upper and 50 < rsi < 80:
            
            take_profit_price = current_price * (1 + TAKE_PROFIT_PERCENT)
            stop_loss_price = current_price * (1 - STOP_LOSS_PERCENT)
            
            return {
                "action": "BELI SCALPING",
                "ticker": ticker_symbol,
                "price": current_price,
                "tp": take_profit_price,
                "sl": stop_loss_price,
                "rsi": rsi
            }
        
        return None # Tidak ada sinyal yang memenuhi kriteria

    except Exception as e:
        logger.error(f"Gagal menganalisis {ticker_symbol}: {e}")
        return None

def format_scalping_signal(signal):
    """
    Membuat pesan notifikasi sinyal yang rapi dan mudah dibaca.
    """
    p = signal
    message = (
        f"🚨 *SINYAL SCALPING TERDETEKSI!* 🚨\n\n"
        f"📈 *Saham:* {p['ticker']}.JK\n"
        f"💰 *Aksi:* {p['action']}\n"
        f"📍 *Harga Entry:* Rp {p['price']:,.0f}\n\n"
        f"🎯 *Target Profit (TP):* Rp {p['tp']:,.0f} (+{TAKE_PROFIT_PERCENT*100:.1f}%)\n"
        f"🛑 *Stop Loss (SL):* Rp {p['sl']:,.0f} (-{STOP_LOSS_PERCENT*100:.1f}%)\n\n"
        f"⚡ *RSI:* {p['rsi']:.2f}\n\n"
        f"⚠️ *Scalping adalah trading berisiko tinggi. Lakukan dengan cepat dan disiplin!*"
    )
    return message

# ==============================================================================
#                     FUNGSI YANG BERJALAN DI BACKGROUND
# ==============================================================================

def monitor_loop(application):
    """
    Looping utama yang berjalan terus-menerus untuk memantau semua saham di WATCHLIST.
    """
    logger.info("🚀 Monitor scalping dimulai...")
    while True:
        try:
            # Hanya analisis jika pasar sedang buka
            if is_market_open():
                logger.info(f"✅ Pasar buka, memulai pemantauan {len(WATCHLIST)} saham...")
                for ticker in WATCHLIST:
                    signal = analyze_for_scalping(ticker)
                    
                    if signal:
                        # Buat kunci unik untuk mencegah notifikasi sinyal yang sama berulang kali
                        signal_key = f"{signal['ticker']}-{signal['price']}"
                        if signal_key not in last_signals:
                            logger.info(f"Sinyal ditemukan untuk {ticker}!")
                            
                            # Hanya kirim notifikasi jika Chat ID sudah benar
                            if CHAT_ID_ANDA and CHAT_ID_ANDA.isdigit():
                                message = format_scalping_signal(signal)
                                application.bot.send_message(chat_id=CHAT_ID_ANDA, text=message, parse_mode='Markdown')
                            else:
                                logger.warning("CHAT_ID_ANDA tidak valid atau belum diatur. Tidak dapat mengirim notifikasi.")
                            
                            # Tandai sinyal ini agar tidak diulang
                            last_signals[signal_key] = time.time()
                
                # Bersihkan sinyal-sinyal lama (lebih dari 1 jam) agar bisa muncul lagi
                current_time = time.time()
                keys_to_delete = [key for key, timestamp in last_signals.items() if current_time - timestamp > 3600]
                for key in keys_to_delete:
                    del last_signals[key]
            
            else:
                # Jika pasar tutup, log status dan tidur lebih lama untuk hemat resource
                jakarta_tz = pytz.timezone('Asia/Jakarta')
                now_in_jakarta = datetime.now(jakarta_tz)
                logger.info(f"😴 Pasar tutup. Waktu saat ini: {now_in_jakarta.strftime('%Y-%m-%d %H:%M:%S %Z')}. Bot tidur 5 menit.")
                time.sleep(300) # Tidur 5 menit
                continue # Langsung ke iterasi berikutnya

        except Exception as e:
            logger.error(f"Error di monitor loop: {e}")
        
        # Jeda sebelum memulai iterasi berikutnya
        time.sleep(CHECK_INTERVAL_SECONDS)

# ==============================================================================
#                      FUNGSI HANDLER DARI TELEGRAM
# ==============================================================================

async def start(update: Update, context: CallbackContext) -> None:
    """Menyapa pengguna saat bot di-start."""
    await update.message.reply_text(
        f"🤖 *Bot Scalping (Versi Final Aman & Terfilter)*\n\n"
        f"Bot hanya aktif saat jam perdagangan BEI (Senin-Jumat, 09:00-16:00 WIB).\n\n"
        f"Saat ini memantau {len(WATCHLIST)} saham.\n\n"
         f"Gunakan perintah berikut:\n"
        f"/lihat - Lihat daftar watchlist\n"
        f"/tambah KODE - Tambah saham (contoh: /tambah MDKA)\n"
        f"/hapus KODE - Hapus saham (contoh: /hapus UNVR)\n"
        f"/status - Lihat status bot"
    )

async def lihat_watchlist(update: Update, context: CallbackContext) -> None:
    """Menampilkan semua saham yang ada di WATCHLIST."""
    if not WATCHLIST:
        await update.message.reply_text("Watchlist saat ini kosong.")
        return
    list_text = "\n".join([f"• {ticker}" for ticker in WATCHLIST])
    await update.message.reply_text(f"📋 *Daftar Watchlist ({len(WATCHLIST)} saham):*\n\n{list_text}")

async def tambah_saham(update: Update, context: CallbackContext) -> None:
    """Menambahkan satu saham ke WATCHLIST dengan validasi."""
    if not context.args:
        await update.message.reply_text("❌ Format salah. Gunakan: `/tambah KODE_SAHAM`\nContoh: `/tambah ASII`")
        return
    
    ticker_to_add = context.args[0].upper()

    # --- AWAL FILTER ---
    # 1. Filter panjang kode (3-5 karakter)
    if not (3 <= len(ticker_to_add) <= 5):
        await update.message.reply_text(f"❌ Kode saham `{ticker_to_add}` tidak valid. Kode saham biasanya 3-5 huruf.")
        return

    # 2. Filter huruf saja
    if not ticker_to_add.isalpha():
        await update.message.reply_text(f"❌ Kode saham `{ticker_to_add}` tidak valid. Hanya boleh mengandung huruf.")
        return

    # 3. Cek apakah sudah ada di watchlist
    if ticker_to_add in WATCHLIST:
        await update.message.reply_text(f"⚠️ `{ticker_to_add}` sudah ada di watchlist.")
        return

    # 4. Cek keberadaan saham di Yahoo Finance (Filter paling penting)
    await update.message.reply_text(f"🔍 Mencari data untuk `{ticker_to_add}...`")
    try:
        stock_check = yf.Ticker(ticker_to_add + ".JK")
        data_check = stock_check.history(period="1d")
        if data_check.empty:
            await update.message.reply_text(f"❌ Tidak ditemukan data untuk saham `{ticker_to_add}.JK`. Pastikan kode saham benar dan terdaftar di BEI.")
            return
    except Exception as e:
        await update.message.reply_text(f"❌ Terjadi kesalahan saat memvalidasi `{ticker_to_add}`. Mungkin kode saham tidak valid.")
        logger.error(f"Error saat validasi {ticker_to_add}: {e}")
        return
    # --- AKHIR FILTER ---

    # Jika lolos semua filter, tambahkan ke watchlist
    WATCHLIST.append(ticker_to_add)
    await update.message.reply_text(f"✅ `{ticker_to_add}` berhasil ditambahkan ke watchlist!")
    logger.info(f"User {update.effective_user.username} menambahkan {ticker_to_add} ke watchlist.")

async def hapus_saham(update: Update, context: CallbackContext) -> None:
    """Menghapus satu saham dari WATCHLIST."""
    if not context.args:
        await update.message.reply_text("❌ Format salah. Gunakan: `/hapus KODE_SAHAM`\nContoh: `/hapus UNVR`")
        return
    
    ticker_to_remove = context.args[0].upper()
    if ticker_to_remove not in WATCHLIST:
        await update.message.reply_text(f"⚠️ `{ticker_to_remove}` tidak ditemukan di watchlist.")
        return
    
    WATCHLIST.remove(ticker_to_remove)
    await update.message.reply_text(f"🗑️ `{ticker_to_remove}` berhasil dihapus dari watchlist.")
    logger.info(f"User {update.effective_user.username} menghapus {ticker_to_remove} dari watchlist.")

async def status(update: Update, context: CallbackContext) -> None:
    """Menampilkan status bot dan pasar."""
    market_status = "BUKA" if is_market_open() else "TUTUP"
    await update.message.reply_text(
        f"✅ Status Bot: Aktif\n"
        f"🕐 Status Pasar: {market_status}\n"
        f"📈 Jumlah Saham Dipantau: {len(WATCHLIST)}\n"
        f"🔍 Interval Pemeriksaan: {CHECK_INTERVAL_SECONDS} detik."
    )

# ==============================================================================
#                                  FUNGSI MAIN
# ==============================================================================

def main() -> None:
    """Fungsi utama untuk menjalankan bot."""
    # Cek apakah token dan chat ID sudah diatur di file .env
    if not TELEGRAM_TOKEN or not CHAT_ID_ANDA:
        print("🚨 ERROR: TELEGRAM_TOKEN atau CHAT_ID_ANDA tidak ditemukan!")
        print("Pastikan Anda sudah membuat file .env dan mengisinya dengan benar.")
        return

    # Membuat aplikasi bot
    application = Application.builder().token(TELEGRAM_TOKEN).build()

    # Mendaftarkan semua handler (penangan perintah)
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("lihat", lihat_watchlist))
    application.add_handler(CommandHandler("tambah", tambah_saham))
    application.add_handler(CommandHandler("hapus", hapus_saham))
    application.add_handler(CommandHandler("status", status))

    # Menjalankan monitor_loop di thread terpisah agar tidak mengganggu proses bot
    monitor_thread = threading.Thread(target=monitor_loop, args=(application,))
    monitor_thread.daemon = True # Thread akan mati saat program utama berhenti
    monitor_thread.start()

    print("✅ Bot Scalping (versi final aman & terfilter) sudah siap! Running...")
    # Menjalankan bot secara polling (menunggu perintah dari Telegram)
    application.run_polling()

def run_bot(): main() 
if __name__ == "__main__": main()