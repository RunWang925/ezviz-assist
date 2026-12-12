@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PY=C:\Users\Zoe\.workbuddy\binaries\python\versions\3.13.12\python.exe
echo ============================================
echo  打包 ESEzvizClient 萤石云商业居自动助手
echo  onedir 模式（启动 0.3s，比 onefile 快 2 秒以上）
echo ============================================
echo.

if not exist config.json (
  echo 缺少 config.json，先复制一份默认配置
  copy /y ..\_scratch\config_default.json config.json >nul 2>nul
)

"%PY%" -m PyInstaller ^
  --noconfirm --clean --onedir --windowed ^
  --name ESEzvizAssist ^
  --icon "assets\app.ico" ^
  --add-data "tpl;tpl" ^
  --add-data "assets;assets" ^
  main.py

if errorlevel 1 (
  echo.
  echo 打包失败
  pause
  exit /b 1
)

echo.
echo 复制资源到输出目录...
if exist tpl xcopy /e /i /y tpl "dist\ESEzvizAssist\tpl" >nul
if exist assets xcopy /e /i /y assets "dist\ESEzvizAssist\assets" >nul

echo.
echo 生成干净配置（清空账号密码，绝不带开发机的密文出去）...
"%PY%" tools\make_example_config.py config.json "dist\ESEzvizAssist\config.json"

echo.
echo 打发布包 + 生成更新清单...
"%PY%" tools\pack_release.py %*

echo.
echo 完成：dist\ESEzvizAssist\ESEzvizAssist.exe
echo 部署到客户机时，把整个 dist\ESEzvizAssist 目录拷过去，
echo 然后在那台机器上运行一次 ESEzvizAssist.exe 填账号密码。
echo 发版本时把 dist\ESEzvizAssist-*.zip 传上去，version.json 一起更新。
pause
