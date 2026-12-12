@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PY=C:\Users\Zoe\.workbuddy\binaries\python\versions\3.13.12\python.exe
echo ============================================
echo  打包 ESEzvizClient 萤石云商业居自动助手
echo  onedir 模式（启动 0.3s，比 onefile 快 2 秒以上）
echo ============================================
echo.

"%PY%" -m PyInstaller ^
  --noconfirm --onedir --windowed ^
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
echo 后处理 + 依赖体检（确认全新机器能直接跑）...
"%PY%" tools\postbuild.py "dist\ESEzvizAssist"
if errorlevel 1 (
  echo.
  echo 依赖体检未通过：有 DLL 在客户机上可能缺失，安装包不生成。
  pause
  exit /b 1
)

echo.
echo 生成干净配置（清空账号密码，绝不带开发机的密文出去）...
"%PY%" tools\make_example_config.py config.json "dist\ESEzvizAssist\config.json"

echo.
echo 打发布包 + 生成更新清单（在线更新用）...
"%PY%" tools\pack_release.py %*

echo.
echo 打单文件安装包（客户双击就装）...
"%PY%" tools\make_setup.py --skip-postbuild

echo.
echo ============================================
echo  两种交付方式，按客户情况选：
echo    1) 安装包：dist\ESEzvizAssist-*-Setup.exe   双击安装
echo    2) 绿色包：dist\ESEzvizAssist-*.zip         解压即用
echo.
echo  静默批量部署： ESEzvizAssist-Setup.exe --silent
echo  在线更新：     把 zip 和 version.json 传到 Release
echo ============================================
pause
