@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

where python >nul 2>nul
if errorlevel 1 goto :no_python

python -c "import segno" >nul 2>nul
if errorlevel 1 (
  echo [bili-srt] 首次运行，正在安装二维码依赖 segno...
  python -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 goto :install_failed
)

python app.py %*
if errorlevel 1 pause
goto :eof

:no_python
echo [bili-srt] 未找到 Python，请先安装 Python 3.10 或更高版本并加入 PATH。
pause
exit /b 1

:install_failed
echo [bili-srt] 依赖安装失败，请手动运行：python -m pip install -r requirements.txt
pause
exit /b 1
