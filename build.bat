@echo off
rem 拂尘一键打包（在 Windows 上双击或在命令行运行）。结果：dist\拂尘.exe
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem 找真正的 Python 3.12（应用商店里那个 python.exe 只是个占位，运行会打开商店）
set PY=
where py >nul 2>nul && py -3.12 -c "import sys" >nul 2>nul && set PY=py -3.12
if not defined PY python -c "import sys; assert sys.version_info[:2]==(3,12)" >nul 2>nul && set PY=python
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY if not exist .venv\Scripts\python.exe (
  echo 没找到 Python 3.12，请先从 python.org 安装（勾选 Add to PATH）
  goto :fail
)

if not exist .venv\Scripts\python.exe (
  echo [1/4] 创建虚拟环境...
  %PY% -m venv .venv || goto :fail
)
echo [2/4] 安装依赖...
.venv\Scripts\python -m pip install -q --upgrade pip
.venv\Scripts\python -m pip install -q -r requirements-dev.txt || goto :fail

echo [3/4] 运行测试（模拟 Windows）...
if not exist .tmp mkdir .tmp
set WINCLEAN_SIM=1
.venv\Scripts\python -m pytest -q tests || goto :fail
set WINCLEAN_SIM=

echo [4/4] 打包...
.venv\Scripts\python packaging\make_icon.py packaging\icon.ico || goto :fail
.venv\Scripts\pyinstaller packaging\fuchen.spec --noconfirm --clean --distpath dist --workpath build || goto :fail

certutil -hashfile "dist\拂尘.exe" SHA256
echo.
echo 完成：dist\拂尘.exe
exit /b 0

:fail
echo 打包失败，见上面的报错。
exit /b 1
