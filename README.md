# NeoCSCP MCP

日本語版: [README.md](README.md) | English: [README_en.md](README_en.md)

**MCPクライアントから、稼働中のNeoCSCPマシンを操作します。** このリポジトリはローカルのstdioベースMCPサーバーを提供し、NeoCSCPのメールボックスインターフェースを名前付きツール、ライブカタログresource、デバッガーhook、機種に依存しないworkflow promptとして公開します。

サーバーは別プロセスとして動作し、メールボックスに要求を書き込み、稼働中アプリケーションからの応答を待ちます。エミュレーターのコード、ROM、メニュー抽出データ、NeoCSCPのドキュメント複製は含みません。マシンとデバイスの情報は、現在動作しているアプリケーションから取得します。

## MCPクライアントから利用できるもの

- ドキュメント化された `device.*`、`observe.*`、`control.*`、`media.*`、`menu.*`、`debugger.*` の各メールボックス操作に対応するツール。ツール名ではドットをアンダースコアに置き換えます。たとえば `control.key` は `control_key` になります。
- 読み込むたびに稼働中アプリケーションから現在のカタログを取得する `neocscp://machine-catalog`。
- ライブカタログ内のdebugger部分を返す `neocscp://debugger-reference`。debuggerの引数やbreakpointの種類は、稼働中アプリケーションの情報が正本です。
- ライブカタログに基づいた操作手順prompt `operate_machine` と、`neocscp://operator-guide`。
- メールボックスのmetadataと取得したPNGをMCP imageとして返す `observe_screenshot`。
- shellを含むフレームをmetadataおよびMCP imageとして返す `observe_shell_screenshot`。
- breakpoint通知やポーリング式の画面条件に使う `debugger_hook_register`、`debugger_hook_list`、`debugger_hook_remove`、`debugger_wait`、`debugger_frame_signature`。

## ワンショットセットアップ

Python 3.10以降が必要です。リポジトリのルートから次を実行します。

```sh
bash scripts/setup.sh
```

このスクリプトは `.venv` を作成し、パッケージとテスト用依存関係をインストールし、メールボックスdirectoryを用意して、絶対パス入りのMCPクライアント設定JSONを出力します。別のdirectoryを使う場合は `NEOCSCP_MAILBOX_DIR` を設定してください。セットアップで作られるメールボックスは、NeoCSCPアプリケーションを起動するまでは空の接続先です。このリポジトリを渡されたLLM向けの手順は [SETUP.md](SETUP.md) にあります。

## メールボックスセッションの開始

アプリケーションの実行ファイルと、既存のマシンhome folderを指定して、セッション開始helperを使います。

```sh
.venv/bin/python scripts/start_session.py \
  --app-binary /path/to/neocscp-machine \
  --home-folder "$HOME/Documents/NeoCSCP/machine-home"
```

helperは毎回新しいメールボックスdirectoryとhome iniを作り、`--mailbox-dir` と `--home-ini` を付けてアプリケーションを起動し、メールボックスspoolの作成を待ってから、対応するMCPクライアント設定を出力します。アプリケーションshellを表示する場合は `--windowed` を追加し、headless実行を意図する場合に限り `--headless` を明示します。メールボックス制御と表示モードは独立しています。

## MCPクライアントの接続

セットアップスクリプトとセッションhelperは、次の形式のJSONを出力します。絶対パスのinterpreterとメールボックスdirectoryを含め、実際に出力されたJSONをそのまま使ってください。

```json
{
  "mcpServers": {
    "neocscp": {
      "command": "/absolute/path/to/neocscp-mcp/.venv/bin/python",
      "args": [
        "-m", "neocscp_mcp",
        "--mailbox-dir", "/absolute/path/to/mailbox-session"
      ]
    }
  }
}
```

接続後、稼働中デバイスのカタログを確認するには `neocscp://machine-catalog` を、操作メモを確認するには `neocscp://operator-guide` を読みます。たとえば、稼働中マシンのカタログに `VK_A` が記載されている場合、`control_key` に `{"action":"tap","virtual_key":"VK_A"}` を渡し、その後 `observe_screenshot` を呼び出して画面を確認できます。別のマシンで使ったキー名やデバイス構成をそのまま仮定しないでください。

サーバーはメールボックス応答の外側statusを確認し、`error`を含むdecode済みpayloadを保持します。deferred操作は固有のrequest IDで照合するため、起動通知など別の応答を要求の結果と取り違えません。`invalid_argument` かつ `byte_count` が正数となるraw memory readは `mcp_outcome: "partial_success"` として提示され、有用な取得byteを失敗扱いにしません。

## 実行時の互換性

ライブカタログを利用するには、稼働中マシンbinaryが `device.catalog` メールボックスcommandをカタログcontrollerへ転送する必要があります。このサーバーはカタログデータを捏造したり同梱したりしません。binaryが `unsupported` / `unknown_command` を返す場合は、そのメールボックスhandlerが有効なbuildを使ってください。X1専用のE2E fixtureは、カタログが利用できない場合も、キー入力とフレーム取得を検査しつつ阻害要因を報告します。

## 重要な動作

- メールボックスdirectoryはsession spoolであり、再利用するprofileではありません。アプリケーションprocessを起動するたびに新しいものを使います。
- メールボックス制御と表示モードは独立しています。`observe_shell_screenshot` でアプリケーションshellを含める場合は `--windowed` を使います。headless実行になるのは `--headless` を明示したときだけです。screenshot toolが返すのはアプリケーション生成のframe artifactであり、任意のdesktop captureではありません。
- debugger toolの使用前に `neocscp://debugger-reference` を読みます。hook通知はMCPのinfoレベルlogging messageとして届くため、クライアント側でlogging通知を受け取ってください。
- `observe.tap_audio` eventはtap feedbackを表し、PCM audio sampleではありません。
- PC-8001では、メールボックス経由のhard resetはfloppy IPLの経路に入りません。
- ROM fileをこのリポジトリに入れないでください。稼働中マシンは自身のhome folderを読み込みます。

## 開発とE2E

```sh
.venv/bin/python -m pytest

# Optional X1-specific fixture smoke test; the fixture passes --headless explicitly.
.venv/bin/python scripts/e2e_x1turbo.py \
  --app-binary /path/to/x1turbo \
  --home-folder "$HOME/Documents/NeoCSCP/x1turboROM"
```

X1専用smoke-test fixtureは、runごとにprivateなhome iniとメールボックスを `.test-run/` の下に作成します。指定されたhomeから必要なX1 ROM/font fileだけを一時homeへsymlinkし、MCP Python clientを通じて接続してライブカタログを読み、キーを送り、`observe_screenshot` がPNG image blockを返すことを確認します。

## ライセンス

このリポジトリはMIT Licenseで公開されています。NeoCSCPのsource treeとは別に管理し、GPLのsourceやドキュメント本文は複製していません。
