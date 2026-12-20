# no-gemini-blink

デスクトップ版 Google Gemini のタスクバー点滅、および自動非表示タスクバーの意図しないポップアップを抑止する Windows 向け常駐 Python スクリプトです。

COM の `ITaskbarList::DeleteTab` でデスクトップ版 Gemini のタスクバーボタンだけを削除しつつ、直前に `FlashWindowEx(FLASHW_STOP)` で点滅フラグを強制停止します。判定にはウィンドウタイトルではなく実行ファイル名（`gemini.exe`）と実行パス（`\google\gemini\` を含む）を使用するため、ブラウザやエディタなどタイトルに「Gemini」を含む他アプリを誤爆しません。

## 特徴

- **外部ライブラリ不要**: Python 標準ライブラリ（`ctypes` 等）のみで動作
- **誤爆防止・アップデート耐性**: 実行パスベースで判定するため、`app-x.y.z` のバージョン更新後もそのまま動作
- **二重起動防止**: Win32 ミューテックス（`CreateMutexW`）により多重起動を自動防止
- **`explorer.exe` 再起動耐性**: 1 秒間隔で監視し、エクスプローラー再起動時も COM オブジェクトを自動再初期化して監視を継続

## 動作環境

- Windows 10 / 11
- Python 3.10 以降
- 外部ライブラリ不要

## 使い方

### 1. バックグラウンドで常駐起動する

コンソールウィンドウを表示せずに常駐させる場合は `pythonw` を使用します。

```powershell
pythonw .\hide_gemini_taskbar.pyw
```

### 2. デバッグログ付きで動作確認する

検出されたウィンドウ情報（HWND・PID・タイトル・実行パス）と各 Win32 / COM API の実行結果を標準出力へ表示します。

```powershell
python .\hide_gemini_taskbar.pyw --debug
```

`Ctrl+C` で終了すると、監視中に非表示にしたウィンドウへ自動で `AddTab` を実行し、タスクバーボタンを復元してから終了します。

### 3. タスクバーボタンを手動で復元する

```powershell
python .\hide_gemini_taskbar.pyw --restore
```

> **注意:** `pythonw` で常駐起動している最中に `--restore` を実行しても、常駐プロセスが 1 秒以内に再びタスクバーボタンを非表示にします。タスクバー表示を元に戻したい場合は、先にタスクマネージャーや PowerShell 等で常駐している `pythonw.exe` を終了してから `--restore` を実行してください。

## スタートアップ登録の手順

Windows サインイン時に自動で常駐起動させたい場合は、ショートカットをスタートアップフォルダに配置します。

1. `hide_gemini_taskbar.pyw` を右クリックし、**「ショートカットの作成」**（Windows 11 では「その他のオプションを表示」内）を選択します。
   - 関連付けが `pythonw.exe` になっていない場合は、作成したショートカットのプロパティを開き、**「リンク先」** を次のように設定してください（パスは環境に合わせて変更）：
     ```text
     pythonw.exe "D:\path\to\no-gemini-blink\hide_gemini_taskbar.pyw"
     ```
2. `Win + R` キーを押して「ファイル名を指定して実行」を開き、`shell:startup` と入力して Enter を押します。
3. 開いたスタートアップフォルダに、手順 1 で作成したショートカットを移動します。

## 既知の挙動

- **`Alt+Tab` からも外れます**: Windows 10 / 11 の仕様により、`ITaskbarList::DeleteTab` を適用したウィンドウはタスクバーだけでなく `Alt+Tab` の一覧からも除外されます。ウィンドウ自体は画面上に残るため、直接クリックして操作できます。
- **最小化からの復帰**: デスクトップ版 Gemini をあらかじめタスクバーにピン留めしておけば、最小化してしまった場合でもピン留めアイコンをクリックすることでウィンドウを元の表示に戻せます。

## ライセンス

[MIT License](./LICENSE)
