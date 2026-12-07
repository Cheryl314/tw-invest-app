name: update

on:
  schedule:
    - cron: "17 10 * * 1-5"
    - cron: "43 0 * * *"
  push:
    branches: [main]
    paths: ["watchlist.txt"]
  workflow_dispatch:

permissions:
  contents: write

concurrency:
  group: update
  cancel-in-progress: false

jobs:
  update:
    runs-on: ubuntu-latest
    env:
      TZ: Asia/Taipei
      TW_INVEST_DB: data/invest.db
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: 抓資料
        run: python tw_invest.py update
      - name: 匯出給看板
        run: python tw_invest.py export --out docs/data.json
      - name: 全市場快照
        run: python tw_invest.py snapshot --out docs/market.json
      - name: 存回 repo
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add data/invest.db docs/data.json docs/market.json watchlist.txt
          if git diff --cached --quiet; then echo "沒有變動"; exit 0; fi
          git commit -m "資料更新 $(date '+%Y-%m-%d %H:%M')"
          git pull --rebase
          git push
