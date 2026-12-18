# Fileharmonic

Fileharmonic je jednoduchá aplikace pro vyhledávání a zobrazení relevantních výsledků na FastShare dle vyhledávaného titulu z The Movie Database (TMDB) . Fileharmonic vrátí odpovídající soubory s odkazy z FastShare, velikostí a dostupnými údaji o obrazu, zvuku a titulcích.

## Podporované formáty a kodeky

| Kategorie | Příklady |
| --- | --- |
| Kontejnery | Matroska (MKV), MP4, MOV, AVI, MPEG-TS |
| Video kodeky | H.264 (AVC), H.265 (HEVC), AV1, VP9, MPEG-2 Video, MPEG-4 Visual (DivX, Xvid) |
| Zvukové kodeky | AAC, AC-3 (Dolby Digital), E-AC-3 (Dolby Digital Plus), Dolby TrueHD, DTS, FLAC, Opus, Vorbis, MP3 |
| Obraz s vysokým dynamickým rozsahem | HDR10, HDR10+, HLG, Dolby Vision |
| Prostorový zvuk | Vícekanálové stopy včetně 5.1 a 7.1, Dolby Atmos |
| Vložené titulky | SubRip (SRT), SSA, ASS, PGS, Timed Text |

## Spuštění na Linuxu v Dockeru

Server potřebuje Docker, volný port `8000` a síťový přístup ke službám FastShare a TMDB. Dockerfile zajišťuje instalaci Pythonu, MediaInfo a dalších závislostí.

### Konfigurace serveru

Správce uloží do samostatného adresáře na serveru soubory `Dockerfile`, `requirements.txt`, `main.py` a `video_metadata.py`. V domovském adresáři mimo složku projektu vytvoří soubor s klíčem k TMDB.

```bash
umask 077
nano "$HOME/fileharmonic.env"
```

Soubor obsahuje jediný řádek. Správce nahradí zástupnou hodnotu vlastním klíčem k TMDB API v3.

```dotenv
TMDB_API_KEY=ukazkovy_klic
```

### Sestavení a spuštění

V adresáři se souborem `Dockerfile` správce sestaví image a spustí kontejner. Docker předá klíč k TMDB aplikaci při spuštění.

```bash
docker build -t fileharmonic .
docker run -d --name fileharmonic --restart unless-stopped \
  --env-file "$HOME/fileharmonic.env" -p 8000:8000 fileharmonic
```

Průběh spuštění zobrazí příkaz `docker logs --tail 50 fileharmonic`. Po spuštění je na adrese `http://IP_SERVERU:8000/docs` dostupná interaktivní dokumentace HTTP API.

## Připojení klientské aplikace

Klient předává přihlašovací údaje k FastShare při každém hledání. Obě rozhraní přijímají stejná pole.

| Pole | Význam |
| --- | --- |
| `title` | Název filmu nebo seriálu. U konkrétní epizody obsahuje také označení řady a dílu, například `S01E02`. |
| `tmdb_id` | Číselný identifikátor filmu nebo seriálu v TMDB. U epizody se používá ID celého seriálu. |
| `is_movie` | Hodnota `true` označuje film, `false` seriál. |
| `year` | Volitelný rok premiéry. |
| `username`, `password` | Přihlašovací jméno a heslo k FastShare. |

### HTTP

Klient odešle formulář metodou `POST` na adresu `/api/process`. Odpověď obsahuje pole `results`. Každá položka zahrnuje identifikátor `id`, název `filename`, odkaz `download_url`, velikost v bajtech `size_bytes` a objekt `metadata` se seznamy stop `video`, `audio` a `text`.

### WebSocket

Klient pro každé hledání otevře spojení na `ws://IP_SERVERU:8000/api/process/ws` a v první zprávě odešle vstupní pole jako JSON. Během hledání dostává zprávy typu `progress` s názvem fáze (`phase`), počtem zpracovaných položek (`processed`) a celkovým počtem (`total`).

| Fáze | Co služba počítá |
| --- | --- |
| `login` | Přihlášení k FastShare |
| `loading` | Dokončené dotazy na FastShare. Pole `found` uvádí průběžný počet nalezených souborů. |
| `filtering` | Soubory prověřené při výběru shod |
| `metadata` | Soubory zpracované při analýze metadat |

Po dokončení server odešle zprávu typu `result` s polem `results`. Při chybě odešle zprávu typu `error`. Klient může hledání přerušit zprávou `{"type":"cancel"}`, kterou server potvrdí zprávou `{"type":"cancelled"}`. Hledání skončí také při odpojení klienta.

## Podmínky užití

Fileharmonic je určen výhradně ke vzdělávacím účelům. Zpřesňuje vyhledávání na FastShare tím, že porovnává výsledky z FastShare API s údaji o titulu, který si uživatel sám zvolil. Každé vyhledávání probíhá pouze na základě požadavku uživatele.

**Uživatel odpovídá za to, co vyhledává a jak s výsledky nakládá.** Fileharmonic už během hledání načítá části vybraných souborů, aby z nich získal technické údaje. Uživatel proto musí před zadáním dotazu ověřit, zda má k hledanému obsahu oprávněný přístup.

Samotné zobrazení odkazu nepotvrzuje oprávnění soubor stáhnout, přehrát nebo dále šířit. Uživatel smí používat pouze účet, k němuž má oprávněný přístup, a je povinen dodržovat autorská práva i podmínky služeb FastShare a TMDB.

**Fileharmonic nevytváří vlastní katalog souborů ani historii vyhledávání.** Přihlašovací údaje k FastShare, výsledky hledání, vzorky souborů a jejich metadata zpracovává v operační paměti pouze po dobu vyřízení požadavku. Při chybě se v provozním záznamu může objevit identifikátor souboru nebo titulu.
