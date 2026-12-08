# zed-toolchain

Офлайн-экспорт расширений и нативных инструментов Zed в два независимых transfer Docker image.

## Extensions

Поместить содержимое этого архива в корень отдельного репозитория `LampaTorsherov/zed-toolchain`. npm-пакеты экспортируются независимо через `LampaTorsherov/npm-toolchain` (ветка `zed`). Запустить **Export Zed extensions (scratch image)** с дефолтами. `max_wasm_api_version=0.7.0` соответствует Stable 1.31.0. Скачиваются готовые архивы из Zed API, не GitHub source snapshots; не выполняется их код. ID проверяются по официальному индексу. При отсутствии обязательного расширения (строка с `!`) workflow останавливается; остальные отсутствующие/несовместимые ID отражаются в отчете. `strict=true` запрещает любые пропуски.

Образ `ghcr.io/lampatorsherov/zed-toolchain:zed-export-run<RUN_ID>-<ATTEMPT>` — linux/amd64 scratch, исключительно данные, размер слоев ограничен оценкой 768 MiB. Содержимое `/export/installed/<id>/` готово к ручной установке. `manifest.json` содержит фактические версии, SHA-256 исходных архивов (архивы отдельно не сохраняются) и статус всех запрошенных ID. Команды извлечения выводятся в Summary GitHub Actions.

```bash
docker pull "$IMAGE"
CID=$(docker create "$IMAGE" /bin/true)
mkdir -p zed-export
docker cp "$CID:/export/." ./zed-export/
docker rm "$CID"
```

На Windows, при закрытом Zed, скопировать нужные директории из `zed-export/installed/` в `%LOCALAPPDATA%\Zed\extensions\installed\`. Например, все отсутствующие расширения (не перезаписывает существующие):

```powershell
$dst = Join-Path $env:LOCALAPPDATA 'Zed\extensions\installed'
New-Item -ItemType Directory -Force $dst | Out-Null
Get-ChildItem .\zed-export\installed -Directory | ForEach-Object {
    if (-not (Test-Path (Join-Path $dst $_.Name))) {
        Copy-Item $_.FullName -Destination $dst -Recurse
    }
}
```

Рекомендуется сначала выбрать нужные расширения: несколько расширений могут претендовать на один язык. При обновлении существующего расширения заменить его отдельную директорию после закрытия Zed. Существующий Go CodeLens не затрагивается, если его нет в наборе. После перезапуска Zed синхронизирует необходимые для remote расширения через SSH. Нативные Linux LSP и другие внешние зависимости автоматически от этого не появятся.

## Scope

В pack намеренно нет MCP/ACP/AI extensions. Набор — широкая подборка кандидатов, не гарантированное число совместимых загрузок. Нативные LSP (например gopls, rust-analyzer, clangd, jdtls, taplo, lemminx, docker-language-server, terraform-ls), отдельные бинарники, Python packages, DAP и внешние JSON/YAML schemas не входят в image расширений; часть из них экспортируется вторым workflow ниже. npm-пакеты не попадают в Zed image: их доставляет существующий npm importer. Список составлен для широкого покрытия, а не исчерпывающая проверка всех адаптеров и всех версий npm. Перед распространением сторонних пакетов проверять лицензии.

## Sources

- https://github.com/LampaTorsherov/npm-toolchain/blob/zed/.github/workflows/export-docker.yml
- https://github.com/LampaTorsherov/npm-toolchain/blob/zed/packages.txt
- https://github.com/zed-industries/extensions/blob/main/extensions.toml
- https://github.com/zed-industries/zed/blob/v1.31.0/crates/extension_host/src/wasm_host/wit.rs
- https://github.com/zed-industries/zed/blob/v1.31.0/crates/extension_host/src/wasm_host/wit/since_v0_6_0.rs
- https://github.com/zed-industries/zed/blob/v1.31.0/crates/languages/src/typescript.rs

## Native tools

Второй независимый workflow **Export Zed native tools (scratch image)** скачивает релизные бинарники Windows/Linux amd64. Список `native-tools.json` содержит кандидатов; по умолчанию выбираются все. `only=package-version-server,delve-shim-dap,docker-language-server` позволяет экспортировать только три обязательных инструмента. У необязательных инструментов отсутствующий или переименованный release asset не ломает весь экспорт, а отражается в `manifest.json`; `strict=true` запрещает пропуски. Для каждой позиции выбирается один стабильный релиз с обеими платформами, проверяются upstream SHA-256 (если опубликован), PE/ELF amd64. Package Version Server закреплён на v0.0.10, Delve shim — на v0.0.4. Для остальных версий выбирается подходящий релиз из 20 последних; Terraform LS — с сервера HashiCorp. Это загрузчик готовых бинарников, не сборка исходников и не гарантия совместимости каждого нового релиза с Zed 1.31.0 или старой ОС.

Образ: `ghcr.io/lampatorsherov/zed-toolchain:zed-native-run<RUN_ID>-<ATTEMPT>`. Извлечение — аналогично Extensions; используйте команды из Summary. Дерево данных:

```text
/export/
  manifest.json
  windows-amd64/
    paths.json
    bin/
    tools/
    debug_adapters/
  linux-amd64/
    paths.json
    bin/
    tools/
    debug_adapters/
```

`bin` — одиночные исполняемые файлы; `tools` — дополнительные файлы релизов, а для clangd, LuaLS, uv, CodeLLDB — полный комплект с исходной структурой. `paths.json` указывает относительный путь к каждому фактически экспортированному executable. Не надо вынимать исполняемый файл многокомпонентного сервера из его каталога: добавьте его каталог в PATH или задайте соответствующему LSP путь и правильные аргументы. Для CodeLLDB, который является DAP, требуется отдельная настройка адаптера. Наличие бинарника само по себе не настраивает все расширения. Дополнительные SDK, схемы, JVM/.NET, Go SDK, gopls и dlv здесь не поставляются.

### Windows

Закройте Zed, скопируйте `windows-amd64` в постоянное место, например `C:\tools\zed-native`, добавьте `C:\tools\zed-native\bin` в пользовательский PATH и перезапустите Zed. Для Delve shim (если экспортирован):

```powershell
$src = 'C:\tools\zed-native\debug_adapters'
$dst = Join-Path $env:LOCALAPPDATA 'Zed\debug_adapters'
New-Item -ItemType Directory -Force $dst | Out-Null
Copy-Item "$src\*" $dst -Recurse -Force
```

### Linux / Remote

Скопируйте `linux-amd64` в постоянное место, например `~/.local/zed-native`. Добавьте `export PATH="$HOME/.local/zed-native/bin:$PATH"` в профиль login shell SSH-пользователя. Для Delve shim (если экспортирован):

```bash
mkdir -p "${XDG_DATA_HOME:-$HOME/.local/share}/zed/debug_adapters"
cp -a ~/.local/zed-native/debug_adapters/. "${XDG_DATA_HOME:-$HOME/.local/share}/zed/debug_adapters/"
chmod +x "${XDG_DATA_HOME:-$HOME/.local/share}/zed/debug_adapters/delve-shim-dap/delve-shim-dap_v0.0.4/delve-shim-dap"
```

При переносе через Windows могут потеряться Linux executable bits. Для однофайловых утилит: `chmod +x ~/.local/zed-native/bin/*`. Для многокомпонентных инструментов лучше извлечь образ непосредственно на Linux, сохранив права и структуру. Не подменяйте системные библиотеки. Переподключите remote workspace после изменения PATH.

### Package Version Server

В Zed v1.31.0 адаптер `NodeVersionAdapter` сначала вызывает `which("package-version-server")`. Поэтому достаточно PATH; при необходимости задайте явный путь в локальных/серверных settings:

```json
{
  "lsp": {
    "package-version-server": {
      "binary": {
        "path": "C:/tools/zed-native/bin/package-version-server.exe",
        "arguments": [],
        "ignore_system_version": false
      }
    }
  }
}
```

На Linux замените путь абсолютным путём к Linux-бинарнику. Остальные настройки `lsp` сохранить, не перезаписывать. Это устраняет попытку скачать сам бинарник с GitHub, но не гарантирует, что сервер сможет получать метаданные версий npm из внутреннего Gitea: это отдельное поведение сервера.

Источники:
- https://github.com/zed-industries/zed/blob/v1.31.0/crates/languages/src/json.rs
- https://github.com/zed-industries/package-version-server/releases/tag/v0.0.10
- https://github.com/zed-industries/delve-shim-dap/releases/tag/v0.0.4
- https://github.com/docker/docker-language-server/releases
