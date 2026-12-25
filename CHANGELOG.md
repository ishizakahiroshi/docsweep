# Changelog

本ファイルは [Keep a Changelog](https://keepachangelog.com/ja/1.1.0/) の考え方を緩く参照しています。
バージョニングは [SemVer](https://semver.org/lang/ja/) に従います。

## [Unreleased]

## [0.10.0] - 2026-12-26

### 上げる前に読む（動きが変わるもの）

- **`--project-dir` の意味が変わった。** 付けたコマンド（`sweep`・`promote`・`auto-triage`・`triage`・`release close`・`undo` など）は、そのフォルダの中の文書だけを対象にする。これまでは設定を読む場所を決めるだけで、対象は roots の全プロジェクトのままだった。`--project-dir` を付けたまま全プロジェクトを片付けていた定期実行やスクリプトは、上げたあとは 1 つのプロジェクトしか片付けなくなるので、`--project-dir` を外す。roots に入っていないフォルダも指定できる。`INDEX.md` と `index-sync` / `index-rebuild` は、今までどおり全プロジェクトを扱う。無いフォルダを渡したときは、終了コード 2 で止める。
- プロジェクトの `.docsweep.yaml` の `archive_dir` に、絶対パスやプロジェクトの外を指す値を書くと、その文書は移さず失敗にする。プロジェクトの外へ移したいときは `~/.docsweep/config.yaml` の `archive_dir` に書く。`types:` の中の `archive_dir` も同じ。
- 作業 queue を symlink でプロジェクトの外へ出している場合は、その先のフォルダを `~/.docsweep/config.yaml` の `trusted_queue_dirs` に書く必要がある（書くまで、その queue の文書は移さず失敗に出る）。junction の queue は書かなくてよい（スキャンルートの外にある queue の文書を Web UI と MCP で開いて直すときだけは、junction でも要る）。
- プロジェクトの `.docsweep.yaml` の `release_tracking.tag_pattern` に独自の正規表現を書くと、設定の誤りとして止まる。直すまでは、そのプロジェクトが対象に入る `sweep`・`promote`・`new` などが、ほかのプロジェクトの分も含めて何もせず、直す場所を出して終了コード 2 で終わる。独自の正規表現を使うときは `~/.docsweep/config.yaml` に書く。
- provenance は `~/.docsweep/config.yaml` でだけ有効にできる。プロジェクトの `.docsweep.yaml` では、無効にすること・`manager: repo` への委譲・台帳の場所の変更（そのプロジェクトか `~/.docsweep` の中の `.csv` だけ）ができる。
- `new` と `provenance init` / `start` は、モデルの ID か表示名を渡したのに出どころ（`--ai-model-source` / `--model-source` / `DOCSWEEP_AI_MODEL_SOURCE`）が無いとき、何も書かずに止まる（終了コード 2）。これまでは、渡した値が警告だけで捨てられ、作成・実行のモデルが `unknown` のまま記録されていた。何も渡さないときは、今までどおり `unknown` で記録する。
- 状態ラベルの前にことばを足した書き方（`[v0.1.0 完了]` など）で状態として読むのは、前置きが版・日付・`draft` のときだけにした。それ以外の前置きのラベルは要修正として出る。
- 配布する pre-commit hook はリポジトリへの写しなので、docsweep を上げただけでは新しくならない。使っているリポジトリでは、この版の `templates/` の `install-hooks.sh`（Windows は `install-hooks.ps1`）をもう一度実行する。
- ほかに、下の Security と Fixed にも、これまで通っていた操作が止まる物がある（Web UI へ自作のスクリプトから送る POST の token、空でないフォルダへの `demo --dir`、無いパスを渡した MCP の `update_*` など）。

### Added

- `provenance check` が、context配分 で種別が done（旧表記 fix）なのに AI実行 の列が無いか空の C を警告するようにした。C を終えてから実行の記録を後で足す、を早く見つけるため。警告なので、既存の文書は不合格にならない。
- `new` が plan を作った直後に、C1 を始める前に打つ `provenance start` の 1 行を表示するようにした。作った md の場所と、`new` に渡した `--ai-*` の値をそのまま写す（分からない値は付けない）。`--split` では最初の子の md を例にする。実装を終えてから start を打つと、終わりの確かめで止まるため。provenance が無効のときと、repo 固有の skill へ任せているときは出さない。
- `provenance start` が、続けて打つ `finish` の形を表示し、`--json` では `finish_command` として返すようにした。`finish` は `--path` を受けないので、`start` の引数を写すと失敗していた。

### Security

- `undo` が、移動ログの行のうち、そのスキャンルート（か作業 queue の実体）の中の文書を指さない行を戻さないようにした。戻さなかった行は `failed` に出る。
- プロジェクトの `.docsweep.yaml` から決まる archive 先を、そのプロジェクトか作業 queue の中に限った。
- PyPI への公開を `v*` タグからだけにし、公開の前にタグ・`pyproject.toml` の版・CHANGELOG の節がそろっているかを確かめるようにした。
- 作業 queue を link でプロジェクトの外へ出しているとき、その先を `undo` と archive 先・参照の書き換えの範囲に入れるのは、junction か、`~/.docsweep/config.yaml` の `trusted_queue_dirs` に書いた先への git に追跡されていない symlink のときだけにした。ファイルシステムのルート・ホーム・プロジェクト・スキャンルートや、それらの祖先を指す link は信じない。junction の queue は今までどおり使える。
- 信じない link の先にある文書は、`sweep` / `promote` / `apply` で動かさない（失敗に出す）。
- link が git に追跡されているかを確かめる `git ls-files` を、リポジトリの設定の fsmonitor・hooks を使わず、パスを字面どおりに読む形で呼ぶようにした。
- provenance 台帳の lock を docsweep 専用の名前（`<台帳>.docsweep-lock`）にし、古い lock を消すのは docsweep が書いたものだけにした。台帳の隣にある利用者の `*.lock` を消さない。
- プロジェクトの `.docsweep.yaml` の `release_tracking.tag_pattern` は、プリセット名（`semver` / `semver_no_v` / `semver_optional_v`）だけを受けるようにした。独自の正規表現は `~/.docsweep/config.yaml` でだけ書ける。
- Web UI の状態を変える要求（POST など）を、Cookie の token だけでは通さないようにした。ヘッダ `X-Docsweep-Token` か form / query の token が要る。看板の画面は今までどおり動く。
- Web UI の状態を変える要求が、別の origin のページ（同じ 127.0.0.1 の別ポートを含む）から来たと分かるときは 403 にした。
- `inject` / `eject` が、プロジェクトの外を指す（または先の無い）symlink の `CLAUDE.md` / `AGENTS.md` を読み書きしないようにした。プロジェクトの中でも、`.git` フォルダの中や Markdown（`.md`）でないファイルを指す symlink は読み書きしない。警告を出して飛ばす。
- 配布する pre-commit hook（`templates/.githooks/docsweep-check.py`）が、作業ツリーではなく commit される中身（index）を検査するようにした。改名・複製した文書も対象にする。中身を読めないときは止める。中身は 1 本の git から 1 件ずつ読み、全部を一度にメモリへ溜めない。
- hook が `work_dir` / `work_policy` / `secret_policy` を docsweep 本体と同じ順（プロジェクトの `.docsweep.yaml` → `~/.docsweep/config.yaml` → 既定）で解き、分からない `work_policy` を private として扱うようにした。PyYAML の無い環境で、行末コメントや字下げした入れ子の行を値に読んでいたのも直した。
- `closeout-check` と `linkcheck` が、plan の「変更予定ファイル」に書かれた UNC パス（`\\host\share\...`）やデバイスパス（`\\?\...`）の存在を確かめず、`git log` にも渡さないようにした。Windows では存在の確認だけで相手のホストへ繋ぎ、利用者の資格情報で認証しようとしていた。`closeout-check` はプロジェクトの外のパスの存在も確かめず、`exists` を `null`（未確認）で返す。
- `[web]` で入る markdown の下限を 3.8.1 に、`[resurrect]` で入る sentence-transformers の下限を 5.6.0 に上げた。公表された弱さのある版（壊れた HTML を含む文書のプレビューが例外で落ちる GHSA-5wmx-573v-2qwq、いまのフォルダにあるモデルと同じ名前のフォルダの Python を確かめずに動かす GHSA-jhr6-gm9c-rqjv）が、上げたあとも残らないようにするため。

### Fixed

- `promote` と `apply --action promote|discard` が、archive 先を拒まれた文書のラベルを書き換えたままにしないようにした（移送先の確かめをラベルの書き換えより先に行う）。
- 同じ文書を archive → `undo` → もう一度 archive した後の `undo` が、いま移したバッチではなく、より古い別のバッチを戻していたのを直した。
- スキャンルートが複数のとき、`undo` が root の並び順で先の root のバッチを戻していたのを直した。いちばん新しく移したバッチを戻し、1 回の操作で複数の root をまたいで移した分は、全部の root でまとめて戻す。
- `release close` が書いた `released_in` を、`undo` で移動と一緒に元へ戻すようにした。
- `/api/cards/raw` が UTF-8 で読めない文書に 500 を返していたのを、422 と理由の文言にした。
- Web UI の編集ペインで原文を読み込めなかった文書（秘密を含むので断られた・UTF-8 で読めない など）に、プレビューの文字列を入れて保存できていたのを直した。原文を読めたときだけ編集・保存でき、カードを素早く切り替えたときの古い応答は捨てる。Ctrl+S で本文を保存するのは、本文の編集欄にいるときだけにした。
- MCP の `archive_done` に `paths` と `auto=True` を一緒に渡し、パスが全部弾かれたとき、全プロジェクトの完了・廃止分を移していたのを直した。何も移さず `errors` を返す。
- `docsweep_policy: never_archive` の文書を、MCP の `archive_done` / `update_status`、Web の archive・一括 archive・ラベル変更、`triage --review` の「完了」「廃止」でも archive へ移さないようにした（`sweep` / `promote` / `apply` と同じ）。ラベルは変わり、移さなかった分は `skipped` に出る。
- `release close` が `archive_refs.scope: repo` を見ていなかったのを直した。`sweep` と同じく、移す前に止める文書（`held`）を外し、repo 全体の参照を書き換え、移した後の検証（`verify`。dry-run では見込み）を返す。検証で問題が見つかったときの終了コードは 2。
- Web UI の看板の archive（一括 archive・ラベル変更に続く archive を含む）と MCP の `archive_done` / `update_status` が `archive_refs.scope: repo` を見ていなかったのを直した。`sweep` と同じく、移す前に止める文書を移さず（`held` と、理由つきで `skipped` に出す）、repo 全体の参照を書き換え、移した後の検証（`verify`。dry-run では見込み）を返す。
- project の作業 queue をスキャンルートの外のフォルダへつないでいると、その文書は看板に出るのに、Web UI と MCP でプレビュー・編集・ラベル変更が拒否されていた（Web は 403、MCP は `path_scope`）。つないだ先が `~/.docsweep/config.yaml` の `trusted_queue_dirs` の中で、`undo`・archive と同じく信じてよい link のときだけ開いて直せるようにした（junction でも宣言が要る）。設定（`secret_policy` など）と `.docsweep/state.json` は、その queue を宣言した project のものを使う。
- frontmatter の 1 項目の書き換え（`due` / 状態 / `owner` など）が、入れ子の mapping やブロック文字列（`notes: |`）の中の同じ名前のキーを先に書き換え、トップレベルの値を変えていなかったのを直した。書き換えるのは字下げのないトップレベルの行だけにし、書いた後にトップレベルの値が新しい値にならないときは書かずに止める。
- `migrate-frontmatter` が古い `status` を置き換えるとき、入れ子の `status:` を先に書き換えていたのを直した。トップレベルの `status` が無いときは書き換えずに飛ばす。
- `workspace migrate-release-tracking` の適用が `.docsweep.yaml` を丸ごと書き直し、コメントを消していたのを直した。変えるキーの行だけを書き換え、コメント・並び・改行は残す。
- 状態の書き換え（Web・MCP の `update_status`・`promote` / `discard`・ラベル変更・`undo`）が、BOM 付きで frontmatter の無い文書の 1 行目の H1 を見つけられず、失敗するか 2 つ目の H1 を書き換えていたのを直した。
- `[Not Done]` `[Partially done]` `[未 完了]` のような否定・部分完了のラベルを「完了」と読み、`sweep` で archive へ移していたのを直した。
- `inject` が、`AGENTS.md` を `CLAUDE.md` への symlink にしている（または逆の）とき、link を通常のファイルに置き換えて 2 つのファイルを分かれさせていたのを直した。link はそのままにし、実体へ 1 回だけ書く。
- 管理ブロックの開始・終了は、行全体がマーカーの行だけを数えるようにした。本文にマーカーの文字列を書くと、`inject` / `eject` がそこから本物のブロックの終わりまでの本文を消していた。開始と終了の行が対にならないときは、書き換えずに警告する。ファイルの先頭に BOM があっても、1 行目のマーカーを数える。
- `eject` が CRLF の `CLAUDE.md` / `AGENTS.md` を LF に書き換えていたのを直した。
- `install-hooks.sh` / `install-hooks.ps1` が、linked worktree では git が読まない場所に hook を置き、「配置しました」と出していたのを直した（`git rev-parse --git-path hooks` へ置く）。`core.hooksPath` を設定済みのリポジトリでは置かずに止まり、そのフォルダの hook から呼ぶ方法を出す。
- hook の `related` のファイル名探索が、親と祖父のフォルダ全体（repo の外を含む）を探し、存在しない参照を見逃していたのを直した。参照元のフォルダと、repo の root までの祖先の直下と `archive/` に限り、名前に glob の文字があってもその名前そのものを探す。
- Web UI の Scan roots の追加・削除が、`docsweep init` の書く `roots:`（字下げの無いリスト）で 500 になり、末尾に改行の無い `config.yaml` では外した root を残したまま「保存した」と返していたのを直した。書く前に読み直し、`roots` が画面の一覧と一致しないときは保存せずに警告を返す。
- 作業 queue を junction / symlink で外へ出したプロジェクトの文書に、Web UI と MCP から期日・snooze・pin などを書くとき、看板が読むのとは別の場所（スキャンルート）の `state.json` に書いていたのを直した。scan と同じく、queue を宣言したリポジトリの `state.json` に書く。
- `closeout-check` が、日本語などを含むパス（git が既定で引用する）の未コミット変更を見落とし、「変更予定ファイル」に変更が残っていても `ready` を返すことがあったのを直した。
- capture の保存（MCP の `capture_save`・Web の `/api/capture/save`・`capture --save-all`）が途中のファイルで書けなくなったとき、書けた分があっても何も保存していないように返していたのを直した。書けた分を `saved` で返す（Web は 500 のまま、本文に `saved` と `count` を付ける）。
- `provenance start` が `context配分` の節の 2 つ目の表（`### 決定事項` の表など）まで書き換え、その表を壊していたのを直した。最初の表の終わりで止める。セルの中の `\|` を区切りとして読み、書き戻すときに列をずらしていたのも直した。
- `docsweep demo --dir` に中身のあるフォルダを渡すと、既存の `.docsweep.yaml` と同名の文書を上書きしていたのを直した。空でないフォルダには作らず、終了コード 2 で止める。
- 看板の「今週 archive した件数」が、archive を数えず `undo` などの行を数えていたのを直した。archive・promote・discard で archive へ移した件数を数える。
- `docsweep ics` の終日予定の `DTEND` が `DTSTART` と同じ日になっていたのを、翌日にした（RFC 5545）。
- Windows で、配布する pre-commit hook の文言が、Git Bash や IDE の git 連携で `不` のような表記や文字化けになっていたのを直した。UTF-8 モードでない Python は、パイプへ ANSI コードページ（cp1252 / cp932 など）で書いていた。stderr がコンソールでないときは UTF-8 で書く。
- macOS の `/bin/bash` で `install-hooks.sh` を実行すると、`core.hooksPath` を設定済みのときの案内と、配置した後の最後の 1 行で「unbound variable」になり、終了コード 1 で止まっていたのを直した。
- UTF-8 モードでない Python（Windows の 3.14 以前）で、日本語の `--help` を cp1252 などのパイプへ出すと `UnicodeEncodeError` で落ちていたのを直した。help は parse_args の中で出るので、コマンドの実行の前に出力を緩める箇所が効いていなかった。
- プロジェクトの `.docsweep.yaml` で決めた archive 先が走査から除かれず、archive 済みの文書が `sweep` のたびに `plan_x_2.md`・`plan_x_2_2.md` と動き続けていたのを直した。版ごとの箱（`archive/v0.2.x`）を archive 先にしているときに、古い版の箱の文書が今の箱へ移っていたのと、archive の中の様子見の文書を `promote` が完了に変えていたのも直した。
- `new` の topic に `:` などファイル名に使えない文字があると、Windows で「生成しました」と出るのに 0 バイトのファイルだけができていたのを直した。使えない文字はファイル名では `-` にし、タイトルには元の文字を残す。
- `index-sync` で索引を作ったあと、`sweep` などが書く `INDEX.md` / `INDEX.json` に、もう無いパスが載っていたのを直した。一覧（`triage`・`find`・`cross` など）も、無くなったファイルを出さず、索引に無いスキャンルートと `--project` で名指しされたプロジェクトは、0 件と答えずに走査する。リポジトリの場所を移したあとの `index-sync` で、古い場所が残っていたのも直した。
- Windows で読み取り専用の文書を `sweep` すると、失敗するたびに archive へ写しが 1 つずつ増えていたのを直した。読み取り専用の文書も 1 回で移る。
- 移送が途中で失敗したときに、記録の無い変更が残って `undo` で戻せなかったのを直した。移動ログの lock は移す前に取り、`promote` と `apply --action promote|discard` は、移せなかった文書のラベルを元に戻す。
- `archive_refs.scope: repo` で、git がリポジトリの状態を答えないとき（所有者が違うと拒まれた・時間切れなど）に、未コミットの変更を守る仕組みが黙って外れていたのを直した。その文書は移さず、理由を失敗に出す。
- `archive_refs.scope: repo` の参照の書き換えが、git で管理された symlink（`CLAUDE.md` を指す `AGENTS.md` など）を通常のファイルに置き換えていたのを直した。link はそのままにし、実体だけを書き換える。
- Linux / macOS で、docsweep が書き換えた文書の権限が本人だけ（0600）に変わっていたのを直した。元の権限を保つ。
- frontmatter の中の `# コメント` の行を見出しと読み、ラベルの変更でコメントのほうを書き換え、見出しだけで `[完了]` にしている文書を要修正にしていたのを直した。
- `migrate-frontmatter --apply` が HTML の文書の先頭に YAML を差し込み、ページを壊していたのを直した。Markdown（`.md`）以外は `skipped` に理由つきで出す。
- `config user.name` と、`new` の最初のリリース管理の質問への回答が、設定ファイルのコメントを全部消していたのを直した。変えるキーの行だけを書き換える。
- 無い名前の `--profile` や壊れた設定ファイルで、Python の Traceback が出ていたのを直した。理由だけを出して終了コード 2 で止まる。
- `serve` を起動し直したあと、新しい初回 URL を開いても、前の起動の Cookie が残っているとブックマークの `/board` が 403 になっていたのを直した。
- 看板で担当・タグなどを保存したあとに本文を保存すると、先に保存した項目がファイルから消えていたのを直した。書きかけの本文があるときは、先に本文の保存を求める。
- 看板の編集欄に書きかけの本文があるまま別のカードを選ぶ・ページを閉じると、確認なしに消えていたのを直した。
- 看板で CRLF の文書を 1 行直すと、確認画面に全行が変更と出て、保存すると改行が LF に変わっていたのを直した。
- 看板のプレビューの「エディタで開く」「フォルダを開く」が、押しても何も起きなかったのを直した。
- 看板で Ctrl+D（ブックマーク）や Ctrl+2 などブラウザの操作をすると、選んでいるカードの期日や状態が書き換わっていたのを直した。「変更▾」を開いている間の数字キーは、そこに出ている番号の選択肢を選ぶ。
- 日本では午前 9 時まで、看板の一括日付の初期値が昨日になり、Shift+D が 2 日前の日付を書いていたのを直した。
- 看板の archive・Undo・提案の採用・ドラッグが失敗したり一部だけ成功したりしたときに、何も出ないか違う説明が出ていたのを直した。文書ごとの理由を出す。一括操作の確認には、絞り込みなどで画面に出ていない件数も出す。
- 看板の `review:` の検索と needs_decision の絞り込みが正しく効かず、cross の画面のプロジェクト名を押しても絞られず、期日の無いカードを「今日」へ落とせなかったのを直した。
- MCP の `update_content` / `update_status` / `update_due` に無いパスを渡すと、新しいファイルができて成功と返るか例外で止まっていたのを直した。`kind: not_found` のエラーを返す。
- MCP の `set_project_enabled` と `docsweep project enable|disable` にプロジェクト名を渡すと、実在しない場所を除外に入れて成功と返していたのを直した。一意な名前はそのプロジェクトとして扱い、当たらない名前はエラーにする。
- Windows で 2 つの archive を同時に始めると、片方が順番を待たずに Permission denied で止まることがあったのを直した。
- archive の途中で元の文書がほかの操作で先に動いていたとき、archive に 0 バイトのファイルが残っていたのを直した。
- `~/.docsweep/config.yaml` を symlink にしていると、`config user.name` が link を通常のファイルに置き換え、link の先の設定には書いていなかったのを直した。
- README の、書いてある通りに打っても動かなかった所を直した（Claude Code への MCP の登録・`capture --from file` の例・`profiles` の例の字下げ）。

### Changed

- 索引（`index-sync`）を使っているとき、`new`・`sweep`・`undo`（Web UI と MCP からの分を含む）のあとに、そのプロジェクトの分だけ索引を自動で更新するようにした。これまでは、作った文書が次の `index-sync` まで一覧に出なかった。索引を作っていないときは何もしない。
- 看板の列の一括ボタン・「全選択」（`a` キーを含む）・プロジェクトでの選択は、検索・絞り込み・「今日は見ない」で画面に出ていないカードを対象にしないようにした。1 枚ずつ選んだカードは、あとで絞り込んでも選んだまま残り、確認に画面に出ていない件数を出す。
- `undo` は、archive した文書が手で消されていて戻せない操作を、飛ばしたことを出してから 1 つ前の操作へ進むようにした。これまでは同じところで失敗し続け、それより前の archive を戻せなかった。`--json` では `skipped` に出る。

## [0.9.2] - 2026-12-18

### Security

- Windows の `notify` が、通知に出す文書のタイトルを PowerShell のスクリプトへ埋め込まず、環境変数で渡すようにした。

## [0.9.1] - 2026-11-28

### Fixed

- `brief` が、検索対象が未登録、作業文書が0件、全件終了、未完了分がすべて保留中の各状態に応じて、日本語・英語で次の操作を案内するようにした（#5）。
- `brief` の「今日の 1 個」と保留中の候補に、プロジェクト直下から開ける文書のパスを表示するようにした（#6）。

### Changed

- 開発用の依存監査で、監査ツールの依存物を除き、docsweep の実行に必要なパッケージを検査するようにした。

## [0.9.0] - 2026-11-15

### Added

- `sweep --path <文書>`（複数指定可）で、移送の候補を明示した文書だけに絞れるようにした。これまでは
  `--root` / `--project` で範囲を絞るしかなく、選んだ文書以外が一緒に移る余地があった。親子・参照・
  未コミット変更の保護は、絞り込んでも外れない。作業 queue の別名（junction / symlink）経由の指定は
  正規の経路として受け付け、任意のファイルの symlink や、同じ文書の二重指定は拒否する。
- `provenance start` が、対象の C の「変更予定ファイル」にすでに未コミットの変更があるとき、
  実装の後に開始を記録している可能性を知らせる警告（`started_after_implementation`）を返すようにした。
  止めはしない。文字出力では標準エラー、`--json` では `warnings` に出る。コミット済みの変更は検出しない。

### Changed

- GitHub Release の本文を、`CHANGELOG.md` のその版の節から作るようにした（`scripts/release_notes.py`。
  PR の一覧と比較リンクはその後ろに続く）。これまでは PR の一覧だけから作っていたため、PR を通さずに出した
  v0.8.0 の本文は比較リンクの 1 行だけで、v0.7.0 にも CHANGELOG の内容が入っていなかった。

### Fixed

- `apply` の `--dry-run` が、文書の種別に許されない状態への変更を、本実行と同じ確かめをせずに通していた
  （例: pending の文書への `relabel --to done`、[廃止] の pending への `resume`）。本実行は終了コード 2 で
  拒否するのに、dry-run は `"status": "done"` を返して 0 で終わっていた。dry-run でも本実行と同じ確かめを通し、
  同じメッセージと終了コード 2 で止める。一括の `promote` の dry-run は、2026-09-11 に同じ形で直していた。
- `closeout-check` が、検証節の PHP の `php -l file.php → No syntax errors detected in file.php` を、
  「errors」という語だけで失敗と読んでいた。コマンドと正常診断が 1 行で揃い、検証節にあるときだけ成功として
  扱う。診断の引用や期待した負例の説明は成功にも失敗にもせず、人の確認（`claimed`）に残す。同じ行に別の失敗や
  非ゼロ終了があれば、正常診断で隠さず失敗のまま出す。
- `brief` の「今日の 1 個」のスコアで、`related` の本数の加点に上限が無かった。`related` を多く書いた古い文書が、
  期日や状態より強く効いて選ばれ続けていた（実例: 17 本で 136 点となり、合計 235.5 点の 58% を占めた）。
  加点に数える本数を 3 本まで（最大 24 点）にした（`DEP_CHAIN_CAP`）。

## [0.8.0] - 2026-10-28

### Added

- `archive_refs.scope: repo` の `sweep` / `promote` の `--dry-run` が、本実行でも残る旧パスの見込みを
  `verify`（`"preview": true`）に出すようにした。これまで dry-run の `verify` は null で、旧パスが残るかは
  本実行まで分からなかった。見込みで残るときは終了コード 1 で、文字の出力は「検証の見込み」と書く。

### Changed

- `--root` に作業 queue 自身（`--root docs/local`）を渡したとき、`sweep` / `promote` /
  `apply`（discard・promote）の本実行を、何も移さずに終了コード 2 で止めるようにした。v0.7.0 は警告だけで、
  移動先が `docs/local/docs/local/archive` と二重になり、repo の `.docsweep.yaml` と移す前に止める仕組みも
  効かないまま移していた。`--dry-run` は従来どおり計画を出し、`--json` のときも標準エラーに警告を出す。
- `closeout-check` が、`docsweep_parent` の無い旧い命名の子 `plan_x-c<N>.md`（ハイフン・接尾辞なし）も
  名前から子として推定するようにした（archive の系統の判定と同じ規則）。

### Fixed

- 移動に伴う本文のパスの書き換え（`archive_refs.scope: repo` と `docsweep mv`）が、バックスラッシュ区切り
  （`docs\local\plan_x.md`）と repo の中を指す絶対パス（`/` 区切り・`\` 区切り）を見ておらず、書き換えず、
  移す前に止める判定にも検証の `stale_refs` にも出なかった。書かれていた区切りのまま書き換え、止める判定と
  検証でも数える。

## [0.7.0] - 2026-10-28

### Added

- `provenance check` が、`## context配分` 表の種別列に `planned` / `done`（旧表記の `plan` / `fix`）
  以外の値があると C ごとに警告するようにした。`in-progress` や途中経過の文章を種別へ書くと、
  表を読む道具がその C を未着手にも完了にも数えず黙って落とすため。合否は変えない。
- `provenance start` が、台帳に記録した AI とモデル（`recorded`）を JSON で返すようにした。AI の種類は
  分かっていてもモデルの ID と表示名が既定値のままなら警告する。グローバル導線は `--model-id` /
  `--model-display` / `--model-source` を毎回渡すよう案内する（`GUIDANCE_VERSION` 15）。環境変数の
  固定値に任せると、途中でモデルを切り替えたセッションでも起動時の値のまま記録されるため。
- Git release tracking を opt-in で追加。`target_release` と正確な `released_in` を分離し、
  `release close` と patch / minor / major bucket archive を提供する。
- 複数リポジトリを本文非収集で棚卸しする workspace migration manifest と、リポジトリ単位の
  原子的 apply / journal 再開経路を追加した。
- `docsweep new` / `new --split` が enabled な project/global の
  `release_tracking.default_target` を明示 target の次に解決するようにした。workspace の
  TTY review では未設定 repo の enable/skip を初回確認でき、skip は `mode: disabled` として
  永続化する。
- 未設定repoからの対話TTY `new` に初回設定を追加し、workspace reviewは棚卸しと最終actionを
  表示してから明示確認した場合だけapplyする。
- `archive_layout: mirror` を追加した。作業 queue 内のサブフォルダ構成を archive 側でも保つ
  （`docs/local/app-a/plan_x.md` → `docs/local/archive/app-a/plan_x.md`）。`archive_partition: release`
  と併用すると `archive/<サブフォルダ>/<版>/` に入る。既定の `flat` は従来どおり archive 直下。
- `docsweep mv <src>... --to <dir>` を追加した。作業 queue の中で文書を移し、その文書を指す
  `docsweep_parent`・パス形式の `related`・本文の Markdown の相対リンク・本文中の repo 相対パス（完全一致）を
  新しいパスへ書き換える（`--no-body` で本文は触らない）。git で追跡されているファイルと archive の中は動かさない。
  `--dry-run` で予定だけを出し、`docsweep undo` で参照ごと戻せる。
- 利用者に見える文言をすべて日本語・英語で切り替えられるようにした（CLI の出力・エラー・`--help`・
  argparse 自身の文言・JSON の理由文・MCP の応答とツール説明・Web UI・注入するルール文・`demo`）。
  表示言語は `--lang` → `DOCSWEEP_LANG` → 設定の `lang`（書いたときだけ）→ OS の表示言語 → `en`。
- 文言と用語をコードから外し、言語ごとの JSON（`docsweep/i18n/locales/<言語>/*.json`）に置いた。
  言語はフォルダを足すと増やせる（`--lang` の選択肢・Web の言語ボタンも自動で増える）。
- 英語の作業文書に対応した。`docsweep new` / capture / demo は文書の言語（`.docsweep.yaml` の
  `lang` → global の `lang` → 表示言語）でテンプレートを作り、概要・変更予定ファイル・完了条件・検証・
  `context配分` の表などの解析は日英どちらの見出しも受け付ける。pre-commit hook も英語の委譲 plan を
  検査でき、文言は隣の `docsweep-check.i18n.json`（`install-hooks` が一緒にコピーする）に置く。
- archive へ移すときに参照を直す範囲 `archive_refs.scope: repo`（CLI は `sweep` / `promote` / `apply` の
  `--ref-scope repo`）を追加した。`docs/local` が git で追跡されていて、`docs/local` の外（他の docs・html・
  json・コードの注釈）からも作業文書が参照される repo 向け。既定の `queue` は従来どおり。`repo` では次をまとめて行う。
  - 参照を直す範囲を repo 全体（git の追跡ファイルと ignore されていない未追跡ファイル、archive の中も含む）へ
    広げ、本文の repo 相対パス（`docs/local/plan_x.md`）も書き換える。html は `href` / `src` の相対リンクも直す。
    書き換えるのは `rewrite_extensions`（既定 `.md` `.html` `.htm` `.txt` `.json`）だけで、`exclude` の glob
    （履歴・旧記録）と、未コミットの変更があるファイルには触らない。
  - 移す前に止める: コード・設定（`code_paths`、または `rewrite_extensions` 以外の拡張子）から参照されている
    文書（`docs/local/` を付けずファイル名だけで書いた注釈も含む）、未コミット・未追跡の変更がある文書、未コミットのファイルから参照されている文書、移すと git の
    ignore から外れる文書、同じ系統（`_c<N>` の名前、旧い命名の `-c<N>`、`docsweep_parent`）の文書が queue に残るもの
    （`sweep` / `promote` だけ）。止めた文書は JSON の `held` に理由と参照元つきで出る。`apply` は止める
    理由があれば何も変えずに終了コード 2。
  - 移した後に検証する: 旧パスの残り・実体のない参照・移す前は届いていたリンクの切れを JSON の `verify` に
    出し、1 件でもあれば終了コード 1（移す前から切れていたリンクは数えない）。
- `sweep --dry-run --json` の `archive_routes` が、`--root` に作業 queue 自身を渡したとき（project の目印が
  無く、root の末尾が `work_dir` と同じ）に `root_is_queue` と警告を出すようにした。この指定では archive 先が
  `docs/local/docs/local/archive` と二重になる。

### Changed

- グローバル導線（guidance）の「続きやって」を、プロジェクトの指示ファイル（`CLAUDE.md` / `AGENTS.md` 等）が
  再開の入口を定めていればそちらを優先し、無ければ `brief` の `today_pick.path` を使う、に改めた
  （`GUIDANCE_VERSION` 14）。看板で次の 1 個を決めているプロジェクトで、指示ファイルと食い違っていたため。
- archive へ移送したとき、同じ project の queue にある他の文書の `docsweep_parent`・パス形式の
  `related`・本文の Markdown の相対リンク（`[text](plan_x.md)` など）を新しいパスへ書き換えるようにした。
  移した文書自身の本文の相対リンクも、移した後の場所から同じ先を指すように直す（bare name の `related`・
  コードの中・URL・もともと切れていたリンクは触らない）。書き換えは
  `sweep` / `promote` / `release close` の JSON の `ref_updates` に出て、移動ログへ `ref_rewrite` として残る。
  `undo` はファイルを戻す前に参照も戻す。
- `undo` は、移す直前に書き換えた状態ラベル（H1 と frontmatter の `docsweep_state` / 旧形式の `status`）も
  元へ戻す。これまでは `promote` / `discard` / Web で `[完了]` にしたときの自動 archive などを undo すると、
  文書が `[完了]` / `[廃止]` のまま queue へ戻り、次の `sweep` でまた archive へ移っていた。archive の後に
  人がラベルを変えていたら、その値は上書きしない。
- `--lang` は表示言語だけを変える。設定で `lang` を決めたリポジトリの文書の言語は変えない。
  状態ラベルを書き換えるときは、文書にすでにあるラベルの言語で書く（1 つの文書に日英を混ぜない）。
- `init` と `inject` の言語の既定を固定の `ja` から、表示言語（`inject` はそのプロジェクトの文書の言語）
  にした。英語の環境で `init --yes` を実行すると `lang: en` が書かれる。
- Web UI で `?lang=` を指定すると cookie に残し、再描画や API のエラーも同じ言語で出す。
  サブページ（graph / brief / cross / resurrect / capture）も `?lang=` に従う。
- 修正: `docsweep context` の出力で、対象・パス・タイトル・状態の 4 行が改行なしで連結されていた。
- 修正: `eject` が日本語の警告文の文字列で UTF-8 の読み取り失敗を判定しており、英語表示では
  `.docsweep.yaml` を purge してしまう経路があった。

- 設定なし、`release_tracking.mode: disabled`、または `archive_partition: flat` のプロジェクトは
  従来の archive 経路を維持する。
- MCP / CLI の検索・frontmatter・SQLite 索引が release metadata を保持する。
- workspace migration は configured work queue と manifest precondition の境界を守り、
  JSON・非 TTY・CI・`--auto` では質問しない。stale input は repo 単位で無変更のまま
  `needs_review` とし、manifest fingerprint と累積 journal 状態を保持する。
- release close は move log 失敗時に frontmatter と移送先を rollback し、rollback 先衝突や
  復旧失敗を実在 path つきで返す。custom tag regex の未一致 optional prefix は空文字として
  archive bucket を計算する。
- configured archive rootがwork queue外でもarchive metadata actionを安全に適用し、move logの
  rollback区間はworker間で排他する。

### Fixed

- 移動に伴う参照の書き換えが、block-style で書かれた `related:`（次の行から `  - docs/local/plan_x.md`）を
  書き換えられず `ref_failed` になり、`sweep` が終了コード 1 で終わっていた。block-style のまま書き換え、
  `undo` も同じ書き方で戻す（Web UI の tags 編集などで block-style を拒む既定の動きは変えない）。
- Windows 用の Web UI 起動スクリプト `docsweep-ui.cmd` が、リポジトリの場所と既定のスキャン先を
  特定の PC のフォルダで決め打ちしていた。リポジトリは `.cmd` の置き場所から決め（別の場所へ
  コピーしたときは環境変数 `DOCSWEEP_REPO`）、スキャン先は `~/.docsweep/config.yaml` の `roots` を
  使う（フォルダをドロップしたときはそちら）。ドライブや置き場所が違う PC でも書き換えずに動く。
- `apply --path` が単一ファイルの操作でも設定済みルート全体を走査していたため、
  `relabel` の連続実行で毎回長く待たされていた。指定ファイルだけを読み込むようにした。
- `inject --global --agent claude` が Claude のグローバル設定に書く取り込みの行を、`@~/.docsweep/guidance.md`
  から中央 guidance.md の絶対パス（`/` 区切りの `@<ホームの絶対パス>/.docsweep/guidance.md`）に変えた。Claude は `~` を
  起動したセッションのホームで展開するため、ホームを変えて Claude を起動するツール経由では別の場所を指し、
  導線が黙って読まれていなかった。パスに空白が入るときだけ、従来の `~` 形式のまま書く。反映は
  `docsweep inject --global` の再実行で行う。
- Windows で stdin が NUL のとき（AI エージェントのシェル実行など）、`isatty()` が True を
  返すため `docsweep new` の release tracking 初回確認と workspace migration の `--review` が
  対話と誤判定して止まっていた。Windows ではコンソールかどうか（GetConsoleMode）まで確かめ、
  非対話なら確認を出さずに警告だけで続ける。
- `sweep`（CLI / MCP / Web の一括）・`promote`・`apply --action discard|promote`・`auto-triage` の
  提案の適用（Web の提案パネルも）・`triage --review`・`--review` のチェックリスト・`release close` が
  移動ログに batch_id を記録していなかったため、
  `docsweep undo` で戻せなかった（sweep は直後に undo を案内し、`undo --help` も promote を戻せると
  書いていた）。利用者の 1 回の操作を 1 バッチとして記録し、参照の書き換えも含めて undo で戻せるようにした。
- `docsweep new plan` の文書に、`closeout-check` が必須にする `## 完了条件` と `## 検証` が無く、
  人が節を書き足すまで `missing_section` で止まっていた。`## 概要` の後に両方を置く
  （設定の `template_sections` に同じ見出しがあればそちらを使い、二重にしない）。生成された節を
  埋めずに同じ見出しを書き足した plan は、`<TODO>` のまま残った節を closeout-check が数えない。
- 文書を archive へ移送したり `docsweep mv` で移したりしても provenance 台帳の `work_path` が移す前の
  場所のままで、`provenance check` が「台帳のwork_pathが現在pathと異なります」と警告し続けていた。
  移送と `undo` のたびに、その文書の `work_id` を持ち移す前の場所を指す行を移動先へ付け替える
  （台帳の不具合で移動は止めず、stderr に 1 行警告する）。既にずれた行は
  `docsweep provenance check --path <md> --fix-work-path` で今の場所へ直せる。
- `docsweep review` のチェックリストで `docsweep_policy: never_archive` の文書を含めて選ぶと、例外で
  止まり、その前に選んだ文書だけが移送されて件数も出なかった。移せなかった文書は `  ! <パス>: <理由>`
  の行で知らせて残りを続け、最後に移送件数と移せなかった件数を出す（`triage --review` と同じ扱い）。
- `triage --review` で md を開けなかったときの文が `開けませんでした: 起動に失敗しました: ...` と
  二重に包まれていた。入力が終わったとき（パイプで流したキーが尽きた等）の終了の案内が、プロンプトと
  同じ行に続いていた。どちらも直した。

## [0.6.0] - 2026-09-11

### Changed

- **`docsweep new` が `owner` を空ではなく実効値で埋めるようにした。** 解決順は
  `~/.docsweep/config.yaml` の `user.name` → `git config user.name` で、どちらも無ければ
  従来どおり空で出す。**OS ログイン名と `"unknown"` へは落とさない**（端末アカウント名は
  人の名前ではなく、owner に入ると表記ゆれの種になる。claim 用の `current_owner` は
  従来の解決順のまま）。`inject --global` が生成する導線にも解決済みの値を埋め込むので、
  AI が手書きする経路でも同じ値になる（`GUIDANCE_VERSION` を 12 へ）。
  空で出していた頃は、値を決めるのが人か AI の判断になり、リポジトリ単位で別表記へ
  分岐していた（同一人物に対して GitHub login / 短縮形 / 日本語氏名 / OS ログイン名の
  4 表記が並存し、近くのファイルを写して伝播していた実測がある）。

### Added

- **`docsweep config user.name --from-github`。** `gh api user --jq .login` で GitHub の
  ログインアカウント名を 1 回だけ解決し、`~/.docsweep/config.yaml` へ凍結する。
  GitHub アカウントはリポジトリ単位で上書きできる `git config user.name` より識別子として
  安定しているが、**md 生成のたびに `gh` は呼ばない**（未導入・未ログイン・オフラインで
  生成結果が変わらないようにするため）。取得に失敗したときは何も書かずに終了する。
- **owner の既定値をプロジェクトの `.docsweep.yaml` の `user.name` で上書きできるようにした。**
  設定の合成自体は以前からあり（グローバル → プロジェクトの順）、owner の解決だけが
  グローバルを直接読んでいたのを合成結果に合わせた。複数人の登録簿を持つリポジトリでは
  owner を各人の安定 key に揃えたいことがあり、グローバル 1 個の値を全リポジトリへ
  押し付けると、そこだけ生成のたびにずれ続ける。`capture` 経由の下書きにも同じ owner を
  載せるので、**md の生まれ方（`new` / `capture`）で owner が変わらない。**
- **`doctor` が `.docsweep/` の Git ignore 漏れを検出するようになった。** `.docsweep/state.json`
  は実行時ファイルだが、採用側の `.gitignore` にその記述が無いことがある（実地調査した 8 リポ中
  3 リポが該当）。ignore 漏れは WARN、追跡済み（tracked）は ERROR として報告する。`.docsweep/`
  が無いリポには何も言わない。**既存利用者は次回の `doctor` 実行で新しい WARN が増えることがある。**
  `templates/.docsweep.yaml` と `templates/CLAUDE.md` にも該当の記述を追記した。

### Fixed

- **`closeout-check` が「失敗が無い」という記述そのものを失敗の言及として扱い、plan を
  閉じられなくしていた。** `エラーが無い` `エラーは出ておらず` のように助詞が `は` 以外の
  否定形が救済されず、`not_ready` の blocker になっていた。検証結果を正直に書くほど
  closeout できない状態だった。
- **`closeout-check` が仕様説明の語や引用中の TODO を未完了として誤検出していた。**
  `エラー文面での改修` のような名詞としての失敗語や、バッククォート内の `` `<TODO>` ``
  を blocker として扱っていた。確信の持てない検出は blocker ではなく人の確認
  （manual check）へ落とすようにした。**検出そのものは 1 つも減っていない。** verdict は
  `not_ready` ではなく `manual_review_required` になる。あわせて archive へ移送済みの
  親 plan を basename で解決し、`parent_moved` の警告を出すようにした。
- **`promote --dry-run` が本実行では移送できない文書まで移送できると予告していた。**
  種別と状態の検証が本実行側にしか無く、下見が実態と食い違っていた（実測で予告 9 件に
  対し実移送 7 件。`pending` 種別は `done` へ遷移できないのが原因）。失敗があるときの
  要約行が「対象なし」と表示される不具合もあわせて直した。
- **pre-commit hook が archive 移送後の `related` ファイル名参照を「存在しない」と誤って
  落としていた。** `related` の正本はファイル名だが、hook に basename 探索が無かった。
  規約どおり書くと移送のたびに落ちる食い違いがあった。あわせて `templates/CLAUDE.md` と
  `docs/conventions.md` へ参照表記の正本を明記した。

## [0.5.0] - 2026-09-04

### Added

- **様子見の卒業期限と、期限到来分だけの明示昇格。** `plan_*.md` / `bugfix_*.md` を
  `[様子見]` へ移すとき、その日から既定 3 日後を卒業期限として frontmatter の `due` に入れる
  （`due.default_offset_days.plan_watching` / `bugfix_watching` で変更可）。
  既に `[様子見]` の文書を再指定した場合は既存の `due` を保護する。
  **`due` の到来だけでは archive しない。** 昇格は `promote --due-expired` を明示したときに限り、
  due 到来（当日を含む）かつ `[様子見]` の文書だけを `[完了]` へ進めて archive へ移す。
  `due` 無し・未来 due・不正 due・`never_archive` は対象外。`sweep` は従来どおり
  `[様子見]` を対象にしない（寝かせを守る不変条件は変更なし）。
- **`apply --watching-days N` / MCP `watching_days=N`。** `--to watching` の遷移にだけ
  卒業期限を今日 + N 日で上書きする。設定ファイルは変更しないので、1 本だけ長く寝かせたい
  ときに `.docsweep.yaml` を触らずに済む。
- **卒業判定の条件を CLI / MCP / 看板で揃えた。** 3 経路とも「当日を含む due 到来」で
  同じ対象を示す。看板の「▼卒業判定」セクションも同じ条件になる。
- **`docsweep demo` を追加。** 使い捨てのサンプル project を一時ディレクトリへ作る。
  overdue / 今日 / 未来 / 期日なし / 保留 / 完了 が 1 画面でそろう md を 8 本と
  `.docsweep.yaml` を生成するので、`scan` も `triage` も `serve` も「空っぽ」にならない。
  記事・SNS デモ・初回体験用。**既存のプロジェクトには触らず、グローバル config の
  `roots` にも登録しない**（`--root <生成先>` を明示して使う）。`--dir` で生成先を指定できる。
- **エラーメッセージからドキュメントへの深リンク。** 未知のサブコマンド・`.docsweep.yaml` の
  YAML パース失敗・出力先エンコーディングの 3 か所で、「何を読めばいいか」を 1 行足す。
  docs/ は wheel に同梱されないのでリンク先は GitHub の URL。`help id` を併記するので
  問い合わせのときに場所を特定できる。`DOCSWEEP_HINTS=0` で抑止できる。
- **一括破壊操作の 2 段階確認。** 対象件数が `bulk_confirm_threshold`（既定 20）以上のとき、
  Web の一括 archive / 一括ラベル変更は `ARCHIVE` / `RELABEL` の打ち込みを求め、
  CLI の `promote` は `--yes` を要求する。**しきい値未満は従来どおり 1 段階のまま。**
  操作ごとにフレーズを変えて惰性の確認を効かなくしてある。`--dry-run` は下見なので求めない。
  非対話が本プロジェクトの不変条件なので、CLI は TTY でもプロンプトを出さない。
- **カードの snooze（今日は見ない）と pin（常に上）。** score の並びに対する人間側の拒否権。
  `.docsweep/state.json` にだけ持ち、**MD 本体には書かない**（文書の状態ではなく見え方のため）。
  snooze は期限が来れば自然に戻る。板面の 💤 トグルで非表示分を半透明で出して解除できる。
- **習慣メトリクス（連続日数と今週の片付け件数）を board へ。** 記録するのは
  「朝の入口を開いた日付」だけで、何を見たかは残さない。`metrics: false`（config）または
  `DOCSWEEP_METRICS=0` で記録ごと止まる。0 件でも責める文言は出さない。
- **カード密度モード（compact / cozy / detailed）と高コントラストの明示トグル。**
  どちらも `localStorage` に残る。`prefers-reduced-motion` も尊重する。
- **focus session。** カードの 🎯 で 1 枚だけ残して他を薄くする。Esc で戻る。
- **初回だけ出る 30 秒クイックツアー（Web・4 ステップ）。** 一度閉じたら再表示しない。
- **キーボード: `g g` / `g e` で最上・最下のカードへ。**
- **プロジェクト固有の本文節（`template_sections`）。** `.docsweep.yaml` と
  `~/.docsweep/config.yaml` に生成種別ごとの追加見出しを宣言でき、`docsweep new` で
  本文へ差し込まれる。同じ見出しはプロジェクト側がグローバル側を置き換え、新しい見出しは
  末尾へ追加する。空リストを指定した種別は継承した追加節をすべて解除する。
- **実装を別 AI へ委譲する plan の書式と検査。** frontmatter に
  `docsweep_delegation: external` を宣言した plan は `## C 詳細` を必須にする。
  `docsweep new plan <topic> --delegate` で雛形を生成でき、`closeout-check` /
  `linkcheck` / `templates/.githooks/docsweep-check.py` が書式を検査する。
  各 C は「目的 1 つ / 変更対象 1〜4 ファイル / 完了条件 3〜6 項目 / その C 単独で
  静的チェックかテストを実行できる」粒度を求める。
- 作業 md の frontmatter に `ai_session_logs` を追加。その md を書いた AI セッションの
  transcript（AI CLI 自身が残す生ログ）のフルパスを記録し、md の記述だけでは追えない判断の
  経緯へ後から会話ログで戻れるようにする。対応は Claude Code / Codex / Grok / Copilot /
  Cursor Agent。Claude Code はセッション ID が環境変数に出るため一致で確定し、それ以外は
  「作業ディレクトリが一致し、直近まで書かれ続けているセッションが 1 つだけ」のときに限って
  記録する（2 つ以上に絞れなければ何も書かない）。opencode は全セッションが単一 SQLite に
  集約され 1 セッションを特定できないため対象外。記録するのはパスだけで内容は読まない。
  `work_policy: private` の queue に限る。`new --ai-session-log <path>` と
  `DOCSWEEP_AI_SESSION_LOG` で明示指定もできる。`provenance start` でも追記するため、
  plan が複数セッションにまたがっても C2 以降の実行を追える（同じパスは重複しない）。
- `provenance init --update` を追加。作成 AI が `unknown` で記録されてしまった work を、
  台帳の authoring 行と frontmatter の `ai_author_*` をまとめて実値へ直せる。
  `execution_id` / `work_id` / `started_at` は変えず、訂正したことは台帳の `notes` へ残す。
- provenance が有効なのに AI metadata を渡さずに `new` / `provenance start` /
  `provenance init` を実行すると、`unknown` で記録される前に stderr へ 1 行警告する
  （作成・記録自体は従来どおり成功する）。
- `new --split N` に `--titles A,B,C` を追加。子 plan のファイル名が
  `plan_<親topic>_c<N>_<short>.md` になり、どの子が何を担当するかがファイル名から読める。

### Changed

- **`context配分` 表の書式を統一した（テンプレートの破壊的変更）。** 種別の語彙を
  `planned` / `done` の 2 つへ揃え、列順を `C / 種別 / 内容 / 備考・注意点` に固定した。
  `bugfix_*.md` にも同じ表を持たせる。既存ファイルは書き換えない（新規生成分から適用）。
  採用者が `templates/CLAUDE.md` を取り込み直す場合は、この書式差分に注意。
- **相対日付と絶対日付の表記を言語ごとに統一した。** board の「今日の 1 個」が
  `19d` という素の英語表記のままだったのを `19 日前` / `19d ago` へ揃え、期日バッジには
  絶対日付と曜日のツールチップ（`期日 2026-08-30（日）`）を付けた。相対表示だけだと
  週をまたいだときに読み違える。
- **キーボード焦点を全操作要素で見えるようにした。** `:focus-visible` の輪郭を
  ボタン・リンク・入力へ統一し、Tab 1 回で board 本体へ入れるスキップリンクを追加した。
  マウス操作時の見た目は変えていない。
- 資料と実装のズレ 6 件を修正（README / `docs/ai-agent-integration.md` /
  `docs/conventions.md` / `templates/.docsweep.yaml` と、capture・inject・status の実装）。
- **設定を書いていないプロジェクトの archive 移送先を、repo 直下 `archive/` から
  `<work_dir>/archive`（既定 `docs/local/archive`）へ変更。** 既定値は
  `work_dir=docs/local` / `work_policy=private` なので、従来の既定は private な作業文書を
  git 追跡され得る場所へ移送していた。`archive_dir` の明示（プロジェクト / グローバル）と
  `work_policy: shared` の repo 直下互換は変えていない。既に repo 直下 `archive/` を
  運用しているプロジェクトには `sweep` が移送先変更の警告を出す。従来どおりにするには
  `.docsweep.yaml` へ `archive_dir: archive` を明示する。**既存ファイルの移動はしない。**
- `sweep` の JSON に `archive_routes` を追加。移送先だけでなく選択根拠
  （`explicit_project` / `explicit_global` / `private_queue` / `shared_root`）を返すので、
  dry-run だけで destination contract を判断できる。移送候補が 0 件でも返す。
- **`new --split N` の子ファイル名を `plan_<親topic>-c<N>.md` から
  `plan_<親topic>_c<N>.md` へ変更**（区切りがハイフンからアンダースコアへ）。
  規約・既存の親子 plan 群・`closeout-check` の子判定フォールバック
  （`^<親stem>_c\d+(?:_|$)`）はいずれもアンダースコアを期待しており、生成器だけが
  外れていた。既存ファイルはリネームしない。
- **`closeout-check --to done` の `受入条件` 欠落を blocker から manual check へ降格。**
  `## 受入条件` が無いときの扱いを `missing_section` の blocker ではなく
  `missing_acceptance_section` の manual check にした。blocker のままだと、
  この規約が明文化される前に書かれた plan が機械的に closeout できず、
  「節を足すこと自体が gate 通過のための作業」になっていた（作者環境で 7 本が同じ理由で止まった）。
  `## 完了条件` / `## 検証` の欠落は従来どおり blocker のまま。`--to watching` は変更なし。
- **`plan_*.md` の必須セクションを配布規約へ明記。** `templates/CLAUDE.md` と
  `docs/conventions.md` は `## context配分` しか必須と書いておらず、
  `## 完了条件` / `## 検証` / `## 受入条件` を要求しているのは実装だけだった。
  さらに「見出しに分類語を入れない」の一覧が `完了条件` / `検証` / `受入` を挙げており、
  必須節そのものと矛盾していた。正規セクションを例外として明示した。

### Fixed

- 秘密ガードが `task-management-and-scheduling-system` のような通常のハイフン語を
  OpenAI API キーと誤検知し、秘密を含まない作業文書の保存を拒否していた問題を修正。
  `sk-` の前に境界表明が無く、語の途中（`ta|sk-...`）から一致していた。
- ja-JP Windows の cp932 コンソールへリダイレクトすると `scan` と `doctor` が
  `UnicodeEncodeError` の raw traceback で落ちていた問題を修正。人間向け出力の装飾記号を
  ASCII 化し、あわせて描画境界だけを緩めて**文書側のデータ**に含まれる表現不能な文字でも
  落ちないようにした（`--json` は stdout のバイト列が契約なので緩めず、表現できない場合は
  短い stderr と exit 2 にする）。ファイル上のデータは変えない。
- Web UI からの scan-roots 更新で、`~/.docsweep/config.yaml` の `roots:` リストの途中に
  コメント行があると、その後ろのエントリが置換されずに残っていた問題を修正。外したはずの
  root が消えず、しかも結果が yaml として妥当なため既存の検証も通っていた。
- `closeout-check` の検証行分類が、`pytest: 0 failed` や `エラーなし` のような**成功の証跡**を
  「検証の失敗」と読んで closeout を止めていた問題を修正。判定を
  未実施 → 正の失敗件数 → ゼロ失敗 summary → 明示成功 → claimed の順に固定し、
  `continue-on-error` のような識別子の一部を失敗語として拾わないようにした。
  `未検出` / `空集合` / `0件` のような曖昧な散文は従来どおり manual review へ回す
  （自動 pass へは緩めていない）。
- inject の guidance ファイル / `.docsweep.yaml` / グローバル config の書き込みが非 atomic
  だった問題を修正（途中で落ちると壊れたファイルが残り得た）。
- **配布フックが必須セクション自体を警告していたのを修正。**
  `templates/.githooks/docsweep-check.py` の分類語チェックは `全体の検証手順` だけを
  例外にしていたため、規約どおりに `## 完了条件` / `## 検証` を書いた plan が
  毎回「H2 見出しに分類語があります」と警告されていた。正規セクション
  （`完了条件` / `検証` / `受入条件` / `変更ファイル` / `変更予定ファイル`）を例外に加えた。
  `### C1 検証` のような非正規の見出しは従来どおり警告する。

## [0.4.0] - 2026-08-10

### アップグレード時の注意

- **本版の適用後に `docsweep index-rebuild` を 1 度実行することを推奨。** 索引の project 単位を
  スキャンルートからリポジトリ（project_root）へ揃えたため、旧採番のファイル行が残る。
  次回の `index-sync` でも自動的に掃除されるが、rebuild の方が確実。
- `docsweep[mcp]` を使っている場合、`mcp` の下限が `1.28.1` に上がる（CVE-2026-59950 対応）。
  古い版に固定している環境では解決に失敗し得るので、依存の pin を見直すこと。

### Added

- OKF v0.2 profile 駆動の frontmatter 状態分離を追加。標準 `status`（`draft` / `stable` /
  `deprecated`）と docsweep の作業状態 `docsweep_state` を別軸で扱い、旧 `status: planned`
  などは読み取り互換と dry-run migration を維持する。
- `okf-check`（read-only Bundle 適合検査）と `okf-profiles` を追加。未知 type / 追加キー /
  欠けた任意フィールド / 壊れた link は warning または受理とし、構造上の error と区別する。
- `export --okf` が同梱 JSON profile を既定で使い、Bundle root `index.md` と v0.2 lifecycle
  frontmatter を生成する。外部 profile は `--okf-profile` を明示した場合だけ読み込む。
- `closeout-check`（read-only）で親 plan と child plan の関係、状態 conflict、完了条件、検証証跡、
  manual gate、Git dirty overlap を JSON で検査できるようにした。`new plan --split` は
  `docsweep_parent` を子へ付け、旧 plan は限定的な filename + related inference のみで互換判定する。
- `work_dir` / `work_policy` / `secret_policy` を追加し、`new` / `capture` / MCP `capture_save` の
  保存先を共通解決する。既定はプロジェクト相対 `docs/local`、private queue は export から除外し、
  Git ignore / tracked 状態と秘密情報を保存前に検査する。

### Changed

- **cytoscape.js 3.30.0 を同梱し、graph ページの CDN 依存を解消した。** これまで graph ページだけが
  実行時に unpkg から取得しており、オフライン環境で描画できず、利用のたびに外部サーバーへ
  アクセスが渡っていた。`docsweep/server/static/cytoscape.min.js` として同梱し、MIT License 全文と
  SHA-256 を `NOTICES.md` に記載した。Web UI の「このアプリについて」も CDN 節を廃して同梱一覧へ
  統合した。なお **graph が描画されなかった原因は CDN 依存とは別**にもう 1 つあり、それは下記の
  Fixed（inline script が CSP に拒否されていた件）で解消している。
- profile のルールを Python ソースから分離し、`docsweep/okf_profiles/<version>.json` で管理する。
  ローカル JSON や commit 固定の GitHub Raw URL を利用できるため、ルール更新だけなら
  docsweep の実装 Release を必要としない。旧形式の廃止時期は別途告知する。
- 作業記録の新規接頭辞を `plan` / `bugfix` / `pending` に整理した。個別リリースの MD は
  `plan_release-vX.Y.Z_*.md`、再利用する手順・参照資料は `manual_*.md` / `reference_*.md` /
  `setup_*.md` とし、旧 `manual_release-*` は履歴互換として読み取る。
- `apply --action relabel` / `promote` / `resume` の状態変更を共通 status service 経由に寄せ、
  H1 と `docsweep_state`（旧形式では `status`）を同期する。relabel は archive を暗黙実行しない。
- `inject` / `init` / shipped templates / README の AI 導線を設定済み work queue 前提へ同期した。

### Security

- **`docsweep[mcp]` の範囲を `mcp>=1.28.1,<2` にした。** 従来の `mcp>=1.0` では
  CVE-2026-59950（fix: 1.28.1）を含む版が install され得た（2026-07-21 監査 F-06）。
  上限を切ったのは **mcp 2.0.0 で `mcp.server.fastmcp` が無くなり、`docsweep mcp` が
  import 時点で落ちる**ため（上限なしだと新規 install が 2.0.0 を掴んで即座に壊れる）。
  2.0 系への対応は次の版で行う。

### Fixed

- **Web UI の graph / brief / capture の 3 ページが、自分自身の CSP に拒否されて
  機能していなかったのを修正した。** サーバーは全レスポンスに `script-src 'self'`
  （`'unsafe-inline'` なし）を付けているのに、この 3 ページだけ処理を inline `<script>`
  （brief は `onclick=` も）で書いていた。ブラウザは実行を拒否するが**画面には何のエラーも
  出ない**ため、症状は「graph が真っ白」「brief のコピー ボタンが無反応」「capture が
  生成ボタンを押しても何も起きない」という**黙った機能停止**だった。処理を
  `/static/{graph,brief,capture}.js` へ出し、データは `<script type="application/json">`
  （実行されないので CSP の対象外）と `data-*` 属性で渡す形に統一した。
  template に inline script / inline イベント属性が入ったら落ちるテストを追加している。
- **`.gitignore` が `docs/local/`（末尾スラッシュ）のとき、新規プロジェクトの 1 本目が
  「private work queue が Git ignore されていません」で作れなかったのを修正した。**
  `git check-ignore` は実在しないパスをディレクトリと判断できないため、queue が未作成の
  初回だけディレクトリ限定パターンに一致しなかった。docsweep 自身のテンプレートと
  ドキュメントが `docs/local/` 表記なので、手順どおり設定した利用者が必ず踏む経路だった。
  末尾スラッシュ付きでも問い合わせるようにした。
- **`fix-conflict --prefer h1` が H1 の値を書き戻せていなかったのを修正した。** 書き戻す値に
  「frontmatter > H1 > filename」で解決済みの state を使っていたため、frontmatter がある
  conflict では **frontmatter 自身の値を自分に書き戻すだけ**になり、`[ok]` を報告しながら
  1 文字も直らなかった（0.3.1 で直したのは `--path` の絞り込み側だけで、この本体は残っていた）。
  H1 の値を本文から取り直すようにし、既に同値なら書き込まないようにした。
- **frontmatter を 1 フィールド書き換えるたびに、本文との間の空行が消えていたのを修正した。**
  frontmatter を判定する正規表現の閉じ `---` の後ろが `\s*` で、直後の空行まで飲み込んでいた。
  tracked な docs では relabel のたびによけいな差分が出ていた。
- **現行の OpenAI API キー形式（`sk-proj-…` / `sk-svcacct-…`）を秘密情報スキャンが
  検出できていなかったのを修正した。** 旧パターンが `sk-` の直後に英数 20 文字以上を
  要求しており、途中に `-` が入る現行形式は 1 件も一致しなかった（`secret_policy: block`
  でも素通りしていた）。併せて Slack / Google API key / Stripe の形式を追加し、
  `PRIVATE KEY` ブロックの検出をアルゴリズム名の列挙から一般化した（DSA / PGP / ENCRYPTED を含む）。
- **`secret_policy` に未知の値（設定の綴り違い等）を渡すと、block が黙って warn に
  なっていたのを修正した。** `off` 以外は `block` として扱う（fail-closed）。無効化できるのは
  明示的な `off` だけになった。
- **private work queue の保護を互換 fallback で外すときに、黙って外していたのをやめた。**
  `work_dir` / `work_policy` が未設定の既存利用者では private queue の検査結果が error から
  取り除かれるが、その内容が警告としても残らず「保護されている」と誤解できる状態だった。
  落とした検査結果は理由と明示方法つきで warning に残す。`export --okf` も同様に、
  work_policy=private の queue を含めた場合は対象プロジェクト名つきで警告し、
  除外した場合は件数を通知する（黙って含めない・黙って減らさない）。
- **`work_dir` を junction / symlink でリポジトリ外へ逃がした構成で、その作業記録が
  別プロジェクトの持ち物として登録されていたのを修正した。** `docs/local` をリンク化すると
  `Path.resolve()` がリポジトリの外へ抜け、実体側から上へ辿っても project marker が見つからず、
  `detect_project_root` の fallback が「スキャンルート直下の先頭セグメント」を project にしていた。
  一方 cwd 判定は実体ディレクトリを見るので別名になり、**`docsweep brief` がエラーも警告も出さずに
  0 件を返していた**（実測: 未完 65 件のリポジトリで 0 件。同じ配置の 20 リポジトリすべてが該当）。
  `work_dir` は「そのプロジェクトの作業キュー」と宣言済みの設定なので、実体パスから宣言元
  プロジェクトへ引き戻す対応表を作り、project 判定の入口で marker 走査より先に引くようにした。
  同じ実体を 2 つのプロジェクトが `work_dir` として宣言している場合は、**黙って片方を採らず
  対応表から外す**（どちらが正しいか機械には決められないため）。通常構成（`docs/local` が実体）の
  挙動は変わらない。
- **索引の project 単位をスキャンルートからリポジトリ（project_root）へ揃えた。**
  索引経由の `WHERE project_id = ?` はスキャンルート名で、索引なしフォールバックは
  `FileRecord.project`（= リポ名）で絞っており、**同じ `--project <リポ名>` が経路に
  よって別の列と比較されていた**。索引が有効だと `docsweep triage --project mer` が
  エラーも警告も出さずに 0 件を返し、「残作業なし」と誤読する状態だった。
  併せて `projects.root_path` は project_root、`files.rel_path` は project_root 相対に
  なる。副作用として、basename が同じスキャンルート（`D:/dev` と `C:/Users/x/dev`）が <!-- secrets-scan: allow --> <!-- doxguard: allow Users -->
  同一 project_id に潰れて互いの登録を消し合う問題も解消した（実測で
  `files_added: 639 / files_deleted: 639 / files_unchanged: 0` だった差分同期が、
  `files_unchanged: 641` の真の no-op になった）。処理順次第で索引が空のまま終わり得た
  危険もなくなる。
  **本修正の適用後は `docsweep index-rebuild` を 1 度実行することを推奨**（旧採番の
  ファイル行は次回の `index-sync` でも自動的に掃除されるが、rebuild の方が確実）。
  掃除した時は stderr に 1 行だけ通知する。空になった project 行は自動削除せず、
  従来どおり `docsweep index-sync --prune-projects` に委ねる。
  `--prune-projects` の現行 ID 算出もスキャンルート単位から「今回の走査で見つかった
  全 project」へ追従させた（直し忘れると生きている project が孤児と誤判定されて
  CASCADE 削除される）。
- `index-sync` / `index-rebuild` の全走査を DB 書き込みより前に完了させるようにした。
  `index-rebuild` は `DELETE FROM files` の直後に走査ループへ入っていたため、走査中に
  落ちると索引が不完全なまま残っていた（下記 junction 問題で実際に壊れた）。
- **`docsweep fix-conflict --path` が効いていなかったのを修正。** `--path` の dest が
  `_add_scope_args` の positional `paths`（スキャンルート）と衝突し、positional 側の
  既定値 `[]` が `append` の結果を潰していたため、**1 件だけ指定したつもりで全 conflict が
  処理対象になっていた**（`--prefer` の向きが合わない conflict まで巻き込むと、完了済み
  plan が未着手へ戻る誤修正になる）。dest を分離し、併せて渡されたパスを
  `resolve().as_posix()` で正規化して Windows のバックスラッシュ表記でも一致するようにし、
  1 件も一致しなかった指定は stderr に警告するようにした（黙って「対象なし」で終わると
  誤指定に気づけない）。
- `index-sync` / `index-rebuild` が、スキャンルート配下に junction / symlink があると
  `ValueError: '...' is not in the subpath of '...'` で中断していたのを修正。
  `FileRecord.path` は `resolve()` 済みのためリンク先がルート外の実体パスに解決され、
  `relative_to(root)` が失敗していた。ルート相対が取れない場合は実体の絶対パスを
  `rel_path` の識別子に使う（表示・移送に使う絶対パスは従来どおり `abs_path` 列を参照する
  ため実害はない）。`index-rebuild` は `DELETE FROM files` の直後にこのループへ入るので、
  中断すると索引が不完全なまま残っていた。

## [0.3.1] - 2026-07-18

v0.3.0 patch。`.docsweep/backup/` 経由で `docs/local/*.md`（家宣言 private）が
公開リポの origin/main に意図せず到達する漏洩事故が実際に発生した（many-ai-cli /
offline-md-editor-viewer / PlainSheet / ShotTTL）ため、書き込み前 backup 機構を
根本から撤去して漏洩経路そのものを消した。同時に `manual_release-*.md` を sweep 対象
type として正式認識した。削除したのは全て内部ヘルパで CLI/MCP の外向き API は無変更。

### Added

- `manual_release-*.md` を内蔵の `manual_release` type として認識し、`[完了]` / `[廃止]`
  に達したリリース記録を通常の `docsweep sweep` で自動 archive できるようにした。

### Fixed

- **`.docsweep/backup/` 経由の docs/local 漏洩を根本対処**。書き込み前に
  `.docsweep/backup/<name>.<ts>` へ md 丸コピーを 30 日保持する `atomic.backup()` 機構を
  丸ごと撤去し、`take_backup` 引数・`backup_dir_for` / `_ensure_gitignored` /
  `_cleanup_backups` および関連定数（`BACKUP_DIR_NAME` / `BACKUP_RETENTION_SECONDS` /
  `GITIGNORE_MARK` / `GITIGNORE_RULE`）を削除。
  背景: 実質 99% の書き込みは `update_line` 経由の 1 行差分（H1 ラベル `[完了]` 化・
  `due:` 差替）で、その世代を md 全文で残すのは過剰。加えて `.docsweep/backup/` を
  gitignore し忘れた公開リポで `docs/local/*.md`（非公開ポリシー宣言済み）が意図せず
  push される事故が実際に発生した（many-ai-cli / offline-md-editor-viewer など）。
  復元は git 側の履歴に一本化し、docsweep はプロジェクト空間内に何も生成しない。
  外部利用者向け API（CLI サブコマンド / MCP tool）は無変更、削除したのは全て内部
  ヘルパのため **v0.3.1（patch）** に留める。既存ユーザーは各プロジェクトの
  `.docsweep/backup/` を手動削除して構わない（`state.json` は温存）。

## [0.3.0] - 2026-07-16

2026-07-16 の ai-audit-prompts / ultracode 監査（52 findings 検出）と、その進言事項 15 件を
全消化した「監査シリーズ完結版」。critical / high の security fix、Cookie 認証への移行、
`cli.py` / `inject.py` の分割 refactor を含む minor bump。互換性維持: URL クエリ認証は
hybrid 経路として残る（v0.4.x で廃止予定）。

### Security

- **[critical]** capture 経路（`POST /api/capture/save` と MCP `capture_save`）の任意ファイル
  書き込みを塞いだ。`save_drafts` に `target_dir` のスキャンルート境界チェックと
  `suggested_filename` の basename 化・`.md` 拡張子検証を導入し、`../evil.md` 系の
  トラバーサルと絶対パス書き込みを拒否する（`CaptureScopeError`）。**トークン漏洩時に
  スタートアップ / 認証情報 / cron 等へ任意書き込みできた実質 RCE 経路を除去**。
- **[medium]** capture 画面（`server/templates/capture.html`）の innerHTML 経路で
  `d.kind` / `d.suggested_filename` を `escapeHtml` 未通しだった箇所を修正（XSS 除去）。
- Web UI 認証を **HttpOnly / SameSite=Strict Cookie と `x-docsweep-token` ヘッダへ移行**。
  初回の `?token=` 付き URL は Cookie へ交換後に token 無し URL へ redirect する
  hybrid モード（URL クエリ認証は v0.4.x で完全廃止予定・本版はその告知フェーズ）。
- `POST /api/config/roots` を `--allow-root-mutation` 起動フラグで守るようになった。
  未指定なら 403、指定時も `/`・`C:\`・HOME 直下の追加は allowlist で常時拒否
  （トークン漏洩時のスキャン範囲拡張＝任意 .md 読取／書換の連鎖を防ぐ）。
- `docsweep/server/sanitize.py` の stdlib HTMLParser フォールバック（88 行）を削除し、
  `nh3` を `web` extras の必須依存に。パーサ実装差に依存した bypass 余地を除去。

### Added

- **CI ワークフロー**（`.github/workflows/ci.yml`）を新設。Python 3.10 / 3.12 マトリクスで
  `pytest` / `ruff check` / `mypy` を回す。mypy は段階導入のため `continue-on-error` で
  警告扱い（既存コードでの初回真っ赤を回避）。
- `--allow-root-mutation` CLI フラグ（上記 Security の項参照）。
- `[project.optional-dependencies].all-lite` extras 新設。`resurrect`（torch/CUDA を
  引きずる GB 級）を除いた実用最小構成（`web,review,mcp,watch`）。大半のユーザーは
  こちらで足りる想定。
- `services/frontmatter.py` に `read_frontmatter(path)` / `read_frontmatter_text(text)` の
  read API を追加。既存 9 モジュールに散っていた `_FRONTMATTER_RE` 直接利用を services
  内に集約するための基盤（下記 Refactor 参照）。
- `services/frontmatter.py` に `FrontmatterBlockStyleError` を追加し、手書き block-style
  list（`tags:\n  - a\n  - b`）を検出したら書き換えを拒否（フロー記法前提の 1 行置換で
  継続行が孤立し YAML パースが壊れる事故を予防）。
- `migrate-frontmatter` を「素の md を OKF 形式に整えるフォーマッタ」へ一般化。従来は
  frontmatter が 1 行でもあると無条件スキップだったが、OKF キー（type/status/tags/owner/
  review_status/related/last_reviewed）が欠けている md へ**不足キーだけを追記**する
  mode=`upgrade` を追加（`due:` だけの部分 frontmatter 等が対象。既存キーの値・行は不変・
  H1 温存の不変条件は維持）。JSON 出力と CLI 表示に `mode` を追加。
- inject の導線（グローバル / プロジェクト）に「新規 md の作成（OKF frontmatter 必須）」節を追加
  （`GUIDANCE_VERSION` 3 → 4）。AI が `docsweep new` を通さず手書きすると `due:` だけの
  最小 frontmatter になり OKF フィールドが欠落する穴を、docsweep 自身の注入ルールで塞ぐ
  （特定の AI ツールに依存しない）。反映には `docsweep inject --global` の再実行が必要。
- pytest を `--strict-markers --strict-config` で厳格化。未宣言 marker と設定ミスを即エラー化。
- `[tool.mypy]` セクション追加（`ignore_missing_imports = true` / `warn_unused_ignores = true`）。
- `[tool.ruff.lint].select` を `E,F,I,UP,B,SIM,RUF` に拡張（バグ検出系 PLE/PIE は次版で
  段階導入予定）。

### Fixed

以下は 2026-07-16 監査で確定した finding のうち、最小修正で対応可能なもの 12 件。

- `engine.relabel_file` を `write_atomic` 経由へ寄せて、atomic.py の宣言（「全ての書き込み
  API はこのヘルパ経由で MD を更新する」）と整合。バックアップと原子的差し替えが効くように
  なり、Web UI 編集中の md を CLI/MCP 側から書き換える race が壊れにくくなる。（A-01）
- `config.load_config` が `postpone_warn_threshold` に文字列や null が入った YAML を読ませ
  られると `ValueError` で全コマンドが起動不能になっていたのを、`_safe_int` フォールバック
  に修正（既定値 3 / 5 へ落とす）。（A-02）
- `docsweep auto-triage --apply` が対象 JSON の欠損や破損で生の traceback を吐いていたのを、
  `FileNotFoundError` / `JSONDecodeError` / `UnicodeDecodeError` を捕捉して exit 2 に修正。
  （A-03）
- 空 `due:` 行（値なし）を含む md への `update_due` で `due:` キーが重複挿入され YAML
  パーサ依存の last-wins になっていたのを、`_DUE_LINE_RE` を `[ \t]` 空白限定に修正して
  1 本置換に。（B-01）
- `inject.save_manifest` を tmp → `os.replace` のアトミック書き込みに変更。inject/eject 中の
  プロセス停止で `injected.json` が truncate → 全プロジェクトの注入履歴（block ハッシュ・
  preset_version）が事実上失われる事故を防止。（B-04）
- `graph` の node id で複数プロジェクトの同名 md（例: 各プロジェクトの `plan_v0.1.md`）が
  basename 衝突していたのを、**衝突時のみ** `project/basename` の複合キーに昇格させる部分
  互換方式で修正（衝突なしの通常ケースは basename のまま・後方互換）。（C-02）
- `brief` の `yesterday_done` が age_days 降順（＝古い順）になっていたのを mtime 降順
  （＝新しい順）に修正。24h ウィンドウ内での自然な並び順に。（C-03）
- `timeline._resolve_date` が `rec.mtime` None のレコード 1 件で TypeError → timeline 全体が
  落ちていたのを、`("", "unknown")` フォールバックに修正。（C-04）
- 対話 `triage --review` を Ctrl+C で中断すると蓄積した判定が全ロスしていたのを、
  `KeyboardInterrupt` を捕捉してここまでの pairs を dispatch するよう修正
  （EOFError と対称の挙動に）。（C-05）
- `atomic.backup` のファイル名 suffix を `time.time()` → `time.time_ns()` に上げ、同一秒内
  2 回書きで前世代を上書きする問題を修正。（A-05）

### Changed / Refactor

- `docsweep/cli.py`（2311 行）を `docsweep/cli/` パッケージに分割。`cli/parser.py`
  （argparse 定義）と `cli/commands/*.py`（読取系 / 書込系 / 特殊系）に責務分離。
  公開エントリ `docsweep.cli:main` と既存 `from docsweep.cli import ...` は `__init__.py`
  の re-export で完全互換。（M-06）
- `docsweep/inject.py`（828 行）を `docsweep/inject/` パッケージに分割。`blocks.py` /
  `manifest.py` / `agent_claude.py` / `agent_codex.py` / `api.py` の 5 モジュールへ責務分離。
  公開 API（`inject` / `eject` / `inject_global` / `eject_global` / `MANIFEST_PATH` / etc）は
  `__init__.py` から re-export され後方互換 100%。（M-10）
- **frontmatter 読み書き API を `services/frontmatter.py` に一本化**。9 モジュール
  （`claim.py` / `context.py` / `related.py` / `migrate.py` / `timeline.py` / `fix_conflict.py` /
  `services/due.py` 他）に散っていた `_FRONTMATTER_RE` 直接利用を services 内に集約。
  `services/due._replace_or_insert_due` は廃し、`services/frontmatter.update_frontmatter_field`
  に統合。9 箇所の drift（`migrate.py:32` が「厳密版が必要」と告白していた既知の負債）を
  解消。（M-07 / M-08）

### Tests

- 97 テスト追加（既存 535 → 632）。内訳:
  - `tests/test_audit_fixes_2026_07_16.py`（16 件）: 上記 Fixed の再現テスト
  - `tests/test_server_routes_extras.py`（17 件）: `/graph` `/resurrect` `/brief` `/cross`
    `/capture` の 200 / 401 / エラー系 smoke
  - `tests/test_cli_smoke.py`（55 件）: 全 CLI サブコマンドの `--help` exit 0 smoke
  - `tests/test_mcp_tools.py` に read 系 smoke 7 件追記
    （`route_intent` / `doctor` / `day` / `list_projects` / `set_project_enabled` /
    `inject_global` / `eject_global`）
  - `tests/test_services_frontmatter.py` に block 記法検出テスト 2 件追記
- Phase 2 (L-01/02/03/04/05) の追加分と合わせて最終 **650 テスト green**。

## [0.2.1] - 2026-07-04

### Fixed

- `serve` を Ctrl+C で停止した際に KeyboardInterrupt のスタックトレースが出ていたのを
  1 行の停止メッセージに変更（Python 3.14 の asyncio.runners 再送出を捕捉）。
- frontmatter と H1 ラベルの status 食い違い warning が Web UI の描画のたびに
  繰り返し出力されていたのを、同一 (path, message) につきプロセス内 1 回に抑制
  （矛盾自体は従来どおり needs_fix フラグで可視化され続ける）。
- 看板左上のロゴがファビコンと異なる「DS」テキストアイコンだったのを、
  favicon.svg と同一画像に統一。
- 狭幅ウィンドウ（埋め込みブラウザ等）でトップバーの「再スキャン」ボタンや編集ペインの
  「プレビュー/編集」タブに `white-space: nowrap` が無く、文字が折り返して縦積みに
  なっていたのを修正。900px 以下では看板と編集ペインを上下 2 段に、640px 以下では
  3 列カードを 1 列に切り替えるレスポンシブ対応も追加。

## [0.2.0] - 2026-07-03

### Added

- **Web UI の英語対応**（plan_v0.2.0-english-support）。看板・設定モーダル・ピッカー・
  brief / capture / cross / graph / resurrect の全画面文言を ja / en 二言語化
  （サーバー側 `docsweep/server/i18n.py`・JS 側 `static/i18n.js` の二層辞書）。
  言語は設定モーダル（⚙）の「日本語 / English」トグルで切替でき、cookie
  `docsweep_lang` に保存される（`~/.docsweep/config.yaml` の `lang:` は変更しない）。
  解決順は `?lang=` クエリ > cookie > `config.lang` > ja。ピッカーの状態ラベルは
  `.docsweep.yaml` の states 二言語辞書から lang 解決するようになった。
- **README.en.md**（英語版 README）を追加し、README.md と相互リンク。
- **About & Licenses 表記**を設定モーダル末尾に追加（アプリ情報・MIT ライセンス表記・
  同梱 OSS: htmx / CDN 参照: cytoscape.js / pip 依存の三層を UI から確認できる。
  正本は NOTICES.md — CDN 節を追記）。
- **Web UI からのスキャンルート管理**（plan_web-roots-management）。設定モーダルに
  Scan roots セクションを追加し、親ディレクトリ・個別プロジェクトフォルダのどちらも
  追加・削除できる（`POST /api/config/roots`）。runtime に即反映しつつ
  `~/.docsweep/config.yaml` の `roots:` キーだけを surgical に書き換えて永続化する
  （他キー・コメントは温存）。最後の 1 個の root は削除不可。

- 注入文言（inject）の英語対応。guidance 導線・due ルール節・ラベル節・AGENTS.md ポインタ・
  管理注記・`.docsweep.yaml` / `~/.docsweep/config.yaml` ひな型コメントを ja / en の二言語化し、
  CLI `inject --lang {ja,en}`（プロジェクト注入では preset の言語を上書き、`--global` の既定は ja）と
  MCP `inject` / `inject_global` の `lang` パラメータを追加。状態ラベルは従来から二言語辞書を
  持っていたため、`lang: en` でラベルも `[Planned]` / `[Done]` 等の英語表記になる。

### Changed

- トップバーの「看板（カンバン）/ Kanban」サブタイトル表記を撤去（バージョン表示のみ残す）。
- `inject --global` の guidance に対応期日（`due:`）ルール節を同梱（guidance_version 3）。
  従来 due ルールはプロジェクト inject のラベル節にのみ含まれ、プロジェクト注入していない
  リポジトリでは AI が frontmatter を付けられなかった。due 節をラベル節から導線（guidance）側へ
  移設し、既定=グローバル 1 回で全プロジェクトに効く／グローバルに寄せたくない場合は
  プロジェクト inject（既定）で同内容が入る、の切り分けを既存フラグ（`--global` / `--no-guidance`）
  だけで完結させた。

## [0.1.0] - 2026-07-03

初回リリース。AI コーディングツール（Claude Code / Codex 等）が生成する
`plan_*.md` / `bugfix_*.md` / `pending_*.md` の蓄積・陳腐化問題を解決する CLI + Web UI + MCP サーバー。

主な機能:

- H1 ステータスラベル（`[完了]` / `[計画]` / `[様子見]` / `[保留]` / `[廃止]`）の機械的読み取り
- 完了したファイルを各プロジェクトの `archive/` へ自動移送
- 陳腐化を「要判断」フラグで可視化
- 複数プロジェクトを横断する INDEX
- AI エージェント向け **MCP サーバー**（`scan` / `triage` / `apply` / `sweep` / `promote` / `summary` / `index` / `inject` / `eject` + 書き込みツール 4 種）
- 個人グローバル設定への運用ルール **`inject --global`**（Claude Code / Codex 対応）
- Web UI: 看板（カンバン）ボード（FastAPI + htmx・`docsweep[web]`）
- 対話レビュー（`--review` / `docsweep[review]`）

以下は初版に含まれる機能の開発経緯別の内訳。

### Added — OKF（Open Knowledge Format）採用 Phase 3（親 plan `okf-adoption_2026-06-29` C3）

- README 冒頭に OKF 互換宣言を追加（[OKF 仕様](https://zenn.dev/knowledgesense/articles/14a874a9f423bb)
  へのリンク + docsweep 固有の追加規約「固定 type 集合・H1 ラベル併用」の明示）
- 配布物 `templates/CLAUDE.md` に OKF 準拠 frontmatter ブロック例・既存採用者向け移行ガイド
  （`migrate-frontmatter` / `fix-related` / `export --okf` / pre-commit hook 案内）を追記
- 配布物 `templates/AGENTS.md` の frontmatter 例を OKF 推奨フィールド込みに更新
  （`type` / `tags` / `owner` / `review_status` / `related` / `last_reviewed`）
- `docs/okf-mapping.md`（新規）— OKF type 語彙 / status 語彙 / review_status 値域と
  docsweep 固定語彙との対応表
- `docs/okf-export-format.md`（新規）— `export --okf` の zip 構造と `okf-manifest.json` 仕様
- **`docsweep export --okf` サブコマンド**を追加（`docsweep/export.py` 新規）
  - スキャン範囲内の plan / bugfix / pending を frontmatter ごとそのまま zip に取り出し、
    OKF 互換語彙との対応表 `okf-manifest.json` を同梱
  - `--out <path>` で出力先指定（既定 `./docsweep-okf-<date>.zip`）
  - `--include-archive` で archive 配下も含める
  - `--project` で特定プロジェクトに絞る
  - `--json` で結果を機械可読出力
  - 「docsweep を抜けても md が腐らない」を実演する材料
- 配布物 pre-commit hook（opt-in）を追加
  - `templates/.githooks/docsweep-check.py` — frontmatter 不整合検知（type/status の値域違反、
    review_status が許容外、related に存在しない md 指定）。docsweep 未インストール環境でも
    動くスタンドアロン実装（PyYAML 無しでも最小 parser でフォールバック）
  - `templates/install-hooks.sh` / `install-hooks.ps1` — 配置スクリプト（POSIX / Windows）

### Added — OKF 採用 Phase 1 / 2 / 4（親 plan `okf-adoption_2026-06-29` C1 / C2 / C4）

- **Phase 1（C1）— frontmatter 併用パーサ + テンプレ + triage 拡張 + インタラクティブ triage**
  - `docsweep/detect.py` を拡張: frontmatter > H1 > filename の優先順で type / status を検出。
    frontmatter と H1 が矛盾する md は warn を出してユーザー判断に委ねる（自動上書きしない）
  - `docsweep new <type> <topic>` のテンプレに OKF frontmatter ブロックを追加
    （`type` / `status` / `tags: []` / `owner:` / `review_status: draft` / `related: []` /
    `last_reviewed: <today>`）
  - `docsweep triage --tag <name>` で frontmatter `tags:` 絞り込み、`--show owner/tags` で
    表示列追加
  - `docsweep triage --review` でインタラクティブ triage（c=完了 / w=様子見 / x=廃止 /
    s=スキップ / l=後で / o=md を開く / q=終了 の 1 キー判定 → 終了時に一括処理）
- **Phase 2（C2）— 一括変換 + related 双方向化 + 陳腐化検知 + 派生コマンド一式**
  - `docsweep migrate-frontmatter --dry-run` / `--apply` — H1 ラベル + ファイル名プレフィックスから
    frontmatter を生成し既存 md に非破壊挿入（H1 ラベルは温存）
  - `docsweep fix-related` — 片側参照 `related: [B]` を B 側にも追記して対称化
  - `docsweep show <file>` — 指定 md を参照している plan/bugfix/pending を逆参照表示
  - `docsweep stale` — `review_status` 別の前倒し陳腐化候補を列挙
    （draft 14 日 / review 7 日 / published `last_reviewed` 90 日経過）
  - `docsweep context <file>` — 本文 + 親 plan + related の bugfix/pending を 1 つの
    AI 用プロンプト文字列で stdout 出力（`--clipboard` で OS クリップボードへ）
  - `docsweep claim <file>` / `--unclaim` — frontmatter の owner を現ユーザーで上書き
    （解決順: `docsweep config user.name` → `git config user.name` → OS ログイン名）
  - `docsweep config user.name <name>` / `user.email <email>` — `~/.docsweep/config.yaml` の
    user 設定を CLI / Web UI 双方から読み書き
  - `docsweep timeline <topic>` — topic を含む plan/bugfix/pending を時系列で列挙
    （`--format markdown|plain|json`）
  - `docsweep find --owner X --tag Y --status 実行中 --review-status draft` — 自由クエリ
  - `docsweep completion bash|zsh|pwsh` — シェル補完スクリプト生成
- **Phase 4（C4）— カンバン Web UI の OKF 対応**
  - カード表示に `tags` バッジ / `owner` / `related` 件数アイコンを追加
  - 詳細パネルに `review_status` / `last_reviewed` / `related` 一覧 / 逆参照を表示
  - tags / owner / related をインライン編集・書き戻し（services/frontmatter.py 経由・
    H1 ラベル温存）
  - 検索バーに `--tag` / `--owner` / `--status` 相当の絞り込み UI を追加
  - Web UI 上で claim / unclaim 可能（CLI の `claim` と同じファイルを更新）

### Added — 看板方式 Web UI と MCP 書き込み口（親 plan `kanban-board-write-ops`）

- frontmatter `due:` の書き込み側基盤を実装
  - `docsweep/atomic.py`: アトミック書き込み（`os.replace` 経由）+ 楽観ロック（`expected_mtime`）+ バックアップ（`.docsweep/backup/`・30 日保持・自動掃除）
  - `docsweep/state.py`: `.docsweep/state.json`（`postpone_count` / `due_history` / `label_history`・v1 スキーマ）の読み書き層
  - 軸 1（ラベル）の遷移時に `postpone_count` を自動リセット（`[計画]→[実行中]` `[実行中]→[様子見]` `[対応中]→[様子見]` `[保留]→[計画]/[実行中]`）
- 書き込み API の services 層（CLI / MCP / Web UI が共通で呼ぶ単一実装）
  - `docsweep/services/due.py`: `update_due` — frontmatter `due:` 書き換え + `postpone_count` インクリメント + 相対指定（`today` / `+1d` / `+1w` / `+1m`）解釈
  - `docsweep/services/status.py`: `update_status` — H1 ラベル書き換え + ファイル種別×ラベル組み合わせバリデーション + 自動リセット連携
  - `docsweep/services/content.py`: `update_content` — 本文全置換（楽観ロック必須）
  - `docsweep/services/archive.py`: `archive_done` — `[完了]` / `[廃止]` のみ移送（`[様子見]` は明示指定でも拒否・寝かせを守る）
- 配布規約 `templates/CLAUDE.md` と運用解説 `docs/conventions.md` に「期日（due）と看板方式」セクションを追加
- 配布設定サンプル `templates/.docsweep.yaml` に `due:` / `web_ui:` セクションのコメント例を追加
- `templates/AGENTS.md` の frontmatter 例に `due:` を追記
- Web UI に **看板（カンバン）ボード**を新設（`/board`・FastAPI + htmx）
  - 3 列レイアウト（🔴やり忘れ / 🟡今日 / 🟢実行中）+ 折りたたみ（▼卒業判定 / ▶未来期日 / ▶期日未設定 / ▶archive 候補）
  - カード UI（ラベルバッジ / 期日バッジ / 先送り回数バッジ + 3 ボタン）
  - ラベル変更（バッジクリック → セグメント、数字キー 1-6）
  - 期日変更（クイック +1d / +3d / +1w / +1m / 任意、キーボード d / w / m）
  - 本文編集ペイン（textarea + Ctrl+S + mtime 競合検出 → 409 Conflict）
  - 列ドラッグ&ドロップは**期日操作のみ**（ラベル変更には使わない・直交軸を守る）
  - 旧 dashboard（`/`）は無改変で残存
- MCP **書き込みツール 4 種**を追加（`docsweep mcp` 経由で AI から呼べる）
  - `update_status(path, new_status, expected_mtime?)` — H1 ラベル書き換え + ファイル種別×ラベル検証 + `postpone_count` 自動リセット + `[完了]` / `[廃止]` で archive 自動連携
  - `update_due(path, new_due, reason?, expected_mtime?)` — frontmatter `due:` 書き換え + 相対指定（`today` / `+1d` / `+1w` / `+1m`）解釈 + `postpone_count` インクリメント + しきい値 warning
  - `update_content(path, new_content, expected_mtime?)` — 本文全置換 + 楽観ロック + H1 欠落警告
  - `archive_done(paths?, auto?)` — `[完了]` / `[廃止]` のみ archive 移送（`[様子見]` は明示指定でも拒否）
- 既存 MCP `triage` の戻り値スキーマを拡張（旧クライアント非破壊）
  - 各 item に `due` / `due_raw` / `due_parse_error` / `overdue_kind` / `overdue_days` / `postpone_count` / `label_history_count` を追加
  - `allowed_actions` 集合に `update_due` / `update_content` を追加
  - `summary` ブロックに `overdue_todo` / `today` / `overdue_graduate` / `future` / `missing_due` のカウントを追加
- パス境界チェック層を新設（`docsweep/security/path.py`）— スキャンルート配下のみ書き込み可・`realpath` 解決後にスコープ境界チェック・`..` 拒否・`.md` ファイルのみ
- 不変条件のホワイトボックステストを追加（`tests/test_invariants.py`）— 物理削除口の不存在を AST レベルで担保
- `Config` に `due:` セクションを追加（`due_warn_threshold` / `due_alert_threshold` / `due_default_offset_days`）— `.docsweep.yaml` の `due:` ブロックから上書き可能
- Web UI / MCP の `update_due` がしきい値を Config から受け取るように配線（`postpone_warn_threshold` / `postpone_alert_threshold` が実際に効くようになった）
- `docsweep new <type> <topic>` で frontmatter `due:` 初期値を自動付与（`Config.due_default_offset_days` から `today + N` を計算）
  - `plan` は既定 today+7、`pending` は today+14、`bugfix` は新規時に付けない（`[様子見]` 遷移時に追記する設計）
  - `--due YYYY-MM-DD` で明示指定、`--no-due` で自動付与を抑止
- Web UI 編集ペイン用に `GET /api/cards/raw` を新規追加 — 編集 textarea を生 MD で初期化（プレビュー HTML のテキスト化では Markdown 構造が壊れるため）
- 受信トレイ (`/`) のサイドバーに「📋 看板（カンバン）」リンクを追加（新旧 UI の導線確保）

### Added — 看板の一括編集（派生 plan `kanban-bulk-edit`）

- 看板の全 7 セクション（3 列 + 卒業判定 + 未来期日 + 期日未設定 + archive 候補）を横断して一括操作:
  - 各カードに checkbox を追加
  - 各セクションヘッダに「全選択 + 4 ボタン（+1d/+1w/着手/廃止）」セット
    - 卒業判定は「着手」の代わりに「完了」、archive 候補は「archive へ」のみ
  - 上部 sticky バー（N 件選択中・+1d/+1w/着手/廃止/archive/解除/画面全選択）
  - キーバインド `a` = 画面全カード選択 / `Esc` = ピッカー閉じ + 選択解除
- Web UI 専用 bulk API 3 種（`/api/cards/bulk/{due,status,archive}`）— 既存 services を for ループで呼ぶ薄いラッパ
  - 部分成功 `{ok:[], failed:[]}` を返す（1 件失敗しても他は続行）
  - スコープ外パス / mtime conflict / validation エラーは個別に `failed[]` に振り分け
  - `[完了]` / `[廃止]` 一括指定で archive 移送が連動（単数 API と同じ閉じた口を通す）
- 確認ダイアログ強化 — `[廃止]` / `[完了]` / archive は ⚠ 強警告メッセージ
- 部分失敗時の集約ダイアログ — 「成功 N 件／失敗 M 件」と失敗 path の先頭 5 件を表示
- カードの「📂 プロジェクト名」バッジをクリックで **プロジェクト単位選択切替**（同じプロジェクトのカードだけ全選択・他プロジェクトは解除・再クリックで全解除）。「1 プロジェクトずつ捌く」ワークフロー用
- バルクバーに **プロジェクト絞り込みドロップダウン**（名前順チェックリスト・部分選択 indeterminate 表示・全 ON / 全 OFF クイックボタン）

### Added — UX 拡張（kanban-bulk-edit 後追加）

- **Undo（直近 archive バッチの取り消し）** — `archive_done` 実行ごとに `batch_id` を生成（`MoveLogEntry` スキーマ拡張）、`undo_last_batch()` で逆操作（archive 配下 → 元の場所へ shutil.move、restore エントリで二重 Undo 防止）。Web UI は archive 後に右下トーストで「↶ Undo」ボタンを 10 秒表示
- `POST /api/cards/undo` — Undo API エンドポイント（services 層のラッパ）
- **カード検索ボックス** — topbar に検索 input（ファイル名・タイトル・概要から絞り込み）。`/` キーでフォーカス・`Esc` でクリア。検索ヒット件数も表示
- **絶対日付指定の一括設定** — バルクバーに「📅 日付」ボタン → date picker dialog → 選択 N 件の `due` を YYYY-MM-DD で一括設定

### Changed — Web UI を看板に集約（plan `consolidate-to-board`）

- 旧 dashboard（`/`）を廃止し、Web UI を **看板（`/board`）一本に集約**
- `/` は `/board` へ **302 リダイレクト**（トークン引き継ぎ）
- 旧 dashboard 専用ルート `GET /list` / `GET /fragment` は削除
- 看板 topbar に **「⚙ 設定・注入」モーダル** を追加（プロジェクト一覧 / inject / eject / グローバル inject Claude・Codex 切替）
- 看板 topbar に **health chip**（上位 5 プロジェクトの最古経過日数を `📊 mer 90d` 形式で表示）
- 旧 dashboard テンプレ・CSS・JS（`dashboard.html` / `_dashboard_body.html` / `_list.html` / `index.html` / `app.css` / `app.js`）は当初残置としたが、その後**物理撤去**（下記 Removed 参照）
- 看板の編集ペインからは引き続き `/preview` `/api/cards/raw` を使用

### Changed

- `docsweep new` で生成される plan / bugfix / pending テンプレから `> 最終更新:` 行を撤去
  （`st_mtime` ベースで判定しており重複情報だったため）
- 配布規約 `templates/CLAUDE.md` と運用解説 `docs/conventions.md` からも
  `> 最終更新: ...` 行の指示・記述を撤去（書く側と読む側を整合）
- 自リポ `CLAUDE.md` 先頭の `> 最終更新:` 行を撤去（ドッグフーディング整合）

### Removed — 旧 dashboard 資産と TS+Vite スタックの撤去（plan `legacy-stack-retirement` C1/C2）

- Web から到達不能になっていた旧 dashboard 資産を物理撤去
  （テンプレ 4 枚 + `static/app.js` / `app.css` + server 内の死コードヘルパ群）
- フロントエンドの TS+Vite+bun ビルドスタック（`src/` / `vite.config.ts` / `tsconfig.json` /
  `package.json` / `bun.lock`）を撤去し、看板の plain JS + `htmx.min.js` に一本化
  （**Python 環境だけで開発・配布が完結**。Node/bun 不要）

### Fixed

- archive 移送先を**対象プロジェクト自身の `.docsweep.yaml` から解決**するように修正。
  sweep / promote は複数プロジェクト横断で動くのに archive 先が起動時の単一 config でしか
  解決されず、`--project-dir` を明示しないとプロジェクト設定の `archive_dir` が無視されていた

### 不変条件（新機能でも厳守）

- 物理削除の口を実装として持たない（最悪でも `archive_done` 止まり・復元可能）
- `[様子見]` は明示指定でも archive されない（寝かせを守る）
- 期日切れだけでは絶対に `[廃止]` 化しない（AI / 人の明示意図が必須）
- Web UI に新しい特権を持たせない（CLI / MCP と同じ services 関数を呼ぶ）
- バインド `127.0.0.1` 固定・スキャンルート配下のみ書き込み可・`realpath` 解決後にスコープ境界チェック

`docsweep/detect.py` の `>` 引用行スキップロジックと
`tests/test_detect.py` の後方互換 fixture は残置（過去ファイルとの互換のため）。

[0.1.0]: https://github.com/ishizakahiroshi/docsweep/releases/tag/v0.1.0
