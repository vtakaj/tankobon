# tankobon

epub の小説をマンガの epub にするハーネス。使い方と工程は README.md にある。ここには、このリポジトリを直すときの決まりを書く。

## 検査

```bash
scripts/check          # lint、テスト、見本の作品の通し（CI と同じ）
scripts/check --quick  # lint とテストだけ
```

- 変更したら `scripts/check` を通す。Stop フック（`.claude/settings.json`）が `--quick` を走らせ、赤いままでは終われない
- `layout.py` か `epubout.py` を直したら、`out/sample/work/pages/` のページ画像を開いて目で見る。テストは絵の見た目を確かめていない
- 実際のモデルと画像生成は、テストでは呼ばない。偽のモデル（`FakeBackend`）と仮の絵（`slate`）で通す

## 設計の約束

破ると `tests/test_repo.py` か `tests/test_flow.py` が落ちる。約束を増やすときは、文章だけにせずテストも足す。

- **層**：`models` → `project` → `epub` `llm` `media` → `layout` `epubout` → `checks` → `context` → `pipeline` → `cli`。下の層は上の層を読み込まない
- **差し替える部品**：`llm/` と `media/` は、ハーネスの中身を読み込まない
- **機械の検査はモデルを呼ばない**：`checks` `layout` `context` は、同じ入力に同じ結果を返す
- **渡す情報は `context.py` で決める**：脚本の担当にはその話の章だけ、ネームの担当と編集者役には原作を渡さない。プロンプトで「見るな」と頼まない
- **ID はハーネスが振る**。モデルが決める ID（人物、場所）はファイル名になるので、`models.Named` で字種を絞る
- **文字と枠はハーネスが載せる**。絵の生成に文字を描かせない
- **ゲートは `pipeline.py` に置く**。CLI やプロンプトに判断を持たせない
- **ひな形と初期値を揃える**：`templates/project/tankobon.yaml` と `project.Config` の値は同じにする

## 変更の手順

- 設定の項目を足す：`project.py` のモデル、ひな形の yaml、README の順に直す
- 工程やコマンドを足す：`pipeline.py`、`cli.py`、`next_action`、README の表を直す
- マンガの決まりを足す：`checks.py` に検査、`tankobon.yaml` に上限、README の「検査しているマンガの決まり」に1行、テストに1件
- プロンプトを足す：`prompts/ja/` に置く。システムと依頼は `---` の行で分ける

## 入れないもの

- 原作の epub、作った作品のフォルダ、`out/`（`.gitignore` で外している。公開リポジトリなので、権利のある本文を入れない）
- API キーなどの秘密。環境変数で渡す
- コミットメッセージと PR 本文に、Claude の署名は付けない

## 文書

- README とコメントは日本語で、簡潔に書く
- 確かめていないことは「今の制約」に書く。確かめたら消す
