# tankobon を直すときの決まり

epub の小説をマンガの epub にするハーネス。Python（uv）で書いている。使い方と工程は README.md にある。
`src/tankobon/` が本体、`tests/` がテスト、`scripts/` が開発の検査、`hooks/` が git のフック。

## コマンド

```sh
uv sync                              # 依存を入れる
scripts/check                        # lint、テスト、見本の作品の通し（CI と同じ）
scripts/check --quick                # lint とテストだけ
uv run pytest -q tests/test_repo.py  # リポジトリの決まりだけ
uv run python scripts/sample.py      # 見本の作品を out/sample に作る
git config core.hooksPath hooks      # clone ごとに1回。コミット前の検査を有効にする
```

## 変更を差し戻すもの

| 関門 | 場所 |
|---|---|
| `scripts/check`（ruff、pytest、見本の通し） | `.github/workflows/check.yml` の `check` ジョブ |
| `epubcheck`（見本の epub） | 同じジョブ。手元には入れていないので、CI でだけかかる |
| `scripts/check --quick` | `hooks/pre-commit`（コミットの前）と、`.claude/settings.json` の Stop フック（Claude Code が作業を終える前） |
| `scripts/check-identity` | `hooks/pre-commit` と CI。作者とコミッターのアドレスが GitHub の noreply でなければ止める |
| `tests/test_repo.py` | `scripts/check` の中。下の「設計の約束」と「リポジトリの決まり」を確かめる |
| main のルールセット `protect-main` | GitHub。main へは PR でしか入れられず、`check` が通らないとマージできない。削除と強制 push は不可。管理者にも例外はない |
| シークレットスキャンと push 保護 | GitHub。秘密を含む push は拒まれる |

ワークフローに経路フィルター（`paths`、`paths-ignore`）を付けない。`check` は必須チェックなので、
フィルターで飛ばした PR にはチェックが報告されず、マージできなくなる。

`layout.py` か `epubout.py` を直したら、`out/sample/work/pages/` のページ画像を開いて目で見る。
テストは絵の見た目を確かめていない。

## 設計の約束

破ると `tests/test_repo.py` か `tests/test_flow.py` が落ちる。約束を増やすときは、文章だけにせずテストも足す。

- **層**：`models` → `project` → `epub` `llm` `media` → `layout` `epubout` `figure` → `checks` → `context` → `pipeline` → `cli`。下の層は上の層を読み込まない
- **差し替える部品**：`llm/` と `media/` は、ハーネスの中身を読み込まない
- **機械の検査はモデルを呼ばない**：`checks` `layout` `context` は、同じ入力に同じ結果を返す
- **渡す情報は `context.py` で決める**：脚本の担当にはその話の範囲の段落だけ、ネームの担当と編集者役には原作を渡さない。絵の生成には、絵に見えること（絵柄、人物の見た目、コマに描くもの）だけを渡し、台詞や口調は渡さない。プロンプトで「見るな」と頼まない
- **ID はハーネスが振る**。モデルが決める ID（人物、場所）はファイル名になるので、`models.Named` で字種を絞る
- **文字と枠はハーネスが載せる**。絵の生成に文字を描かせない
- **図解はハーネスが描く**。位置の関係の正しさが要る図（`figure: true` のコマ）は、絵の生成に出さない。部品は `models.Shape`、描画は `figure.py`
- **ゲートは `pipeline.py` に置く**。CLI やプロンプトに判断を持たせない
- **ひな形と初期値を揃える**：`templates/project/tankobon.yaml` と `project.Config` の値は同じにする

## リポジトリの決まり

`tests/test_repo.py` が確かめる。

- 原作の epub、`.env`、作った作品のフォルダ、`out/` を入れない。公開リポジトリなので、権利のある本文を入れない
- 作者の環境に固有のパス（ホームの下の場所など）を、配るファイルに書かない
- コミットのアドレスは GitHub の noreply にする。ほかのアドレスを入れると、消すには履歴の書き換えが要る
- ワークフローの権限は `contents: read` にし、アクションはコミットの SHA で固定する。版は Dependabot が上げる
- README に書くコマンドは、実際にあるものだけにする。コマンドを足したら README にも書く

これは機械では確かめていないので、自分で守る。

- テストでは、実際のモデルと画像生成を呼ばない。偽のモデル（`FakeBackend`）と仮の絵（`slate`）で通す
- API キーなどの秘密は環境変数で渡す。ファイルに書かない
- コミットメッセージと PR 本文に、Claude の署名は付けない

## 変更の手順

- 設定の項目を足す：`project.py` のモデル、ひな形の yaml、README の順に直す
- 工程やコマンドを足す：`pipeline.py`、`cli.py`、`next_action`、README の表を直す
- マンガの決まりを足す：`checks.py` に検査、`tankobon.yaml` に上限、README の「検査しているマンガの決まり」に1行、テストに1件
- プロンプトを足す：`prompts/ja/` に置く。システムと依頼は `---` の行で分ける

## 言葉

- 文書、コメント、コミットメッセージ、利用者に出す文は、日本語で簡潔に書く
- 確かめていないことは、README の「今の制約」に書く。確かめたら消す

## サンドボックスで失敗するが、コードの不具合ではないもの

- `open` と `osascript` は止められる。ページ画像は、画像を読むツールで見る
- `gh` と `git push` は、ネットワークの制限で失敗することがある
- 実際のモデル（`anthropic`、`claude-cli`）と画像生成のコマンドは、外へ出るので検査では呼ばない
