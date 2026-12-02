# InternHunt

Kişisel staj bulma aracı: Türk ve uluslararası ilan sitelerini tarar, SQLite'ta
tutar, Jinja2 + HTMX arayüzü ve JSON REST API ile sunar.

> Bu proje milestone'lar halinde ilerliyor; geliştirme kuralları ve
> mimari notlar **[AGENTS.md](AGENTS.md)** dosyasındadır. Tam belgelendirme
> (Görev Zamanlayıcı, konteyner, VPS kurulumu) milestone 7'de yazılacak.
## Hızlı başlangıç (PowerShell)

```powershell
# Gereksinimler: Python 3.12+ ve uv (https://docs.astral.sh/uv/)
uv sync                     # .venv kur + bağımlılıkları yükle
uv run pytest               # testleri çalıştır
uv run python -m internhunt serve   # http://127.0.0.1:8000
```

İlk çalıştırmada `data/internhunt.db` oluşturulur ve demo verilerle doldurulur
(`config.yaml` → `seed_demo_data`). API dokümantasyonu: <http://127.0.0.1:8000/docs>.
