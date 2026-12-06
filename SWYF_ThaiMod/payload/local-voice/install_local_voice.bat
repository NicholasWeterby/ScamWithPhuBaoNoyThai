@echo off
chcp 65001 >nul
title SWYF Thai - ติดตั้งเสียงโลคอล
echo ============================================================
echo  ติดตั้งเสียงโลคอล - ม็อดภาษาไทย SWYF
echo  ใช้การ์ดจอ NVIDIA ทำเสียงไทยในเครื่อง ฟรี ไม่ต้องใช้เน็ตตอนเล่น
echo  ดาวน์โหลดประมาณ 5 GB ครั้งเดียว ห้ามปิดหน้าต่างนี้จนกว่าจะเสร็จ
echo ============================================================
set "MODDIR=%~1"
set "SRC=%~dp0"
set "ROOT=%LOCALAPPDATA%\SWYF_ThaiVoice"
set "PY=%ROOT%\venv\Scripts\python.exe"
set "PYW=%ROOT%\venv\Scripts\pythonw.exe"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
set "PYTHONUTF8=1"
if "%MODDIR%"=="" goto :nomod

where uv >nul 2>nul
if not errorlevel 1 goto :haveuv
echo [1/5] ติดตั้ง uv ตัวจัดการ Python ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
:haveuv

if exist "%PY%" goto :havevenv
echo [2/5] สร้าง Python 3.11 ...
uv venv "%ROOT%\venv" --python 3.11 || goto :fail
:havevenv

"%PY%" -c "import torch,sys; sys.exit(0 if torch.cuda.is_available() else 1)" >nul 2>nul
if not errorlevel 1 goto :havetorch
echo [3/5] ติดตั้ง PyTorch CUDA 12.8 ประมาณ 3 GB ...
uv pip install --python "%PY%" torch==2.7.1 torchaudio==2.7.1 --index-url https://download.pytorch.org/whl/cu128 || goto :fail
:havetorch

"%PY%" -c "import f5_tts_th, soundfile" >nul 2>nul
if not errorlevel 1 goto :havef5
echo [4/5] ติดตั้ง F5-TTS-THAI ...
uv pip install --python "%PY%" f5-tts-th soundfile || goto :fail
:havef5

echo [5/5] คัดลอกเสียงต้นแบบ แล้วโหลดโมเดลเสียงไทย ประมาณ 1.5 GB และทดลองพูด ...
if not exist "%ROOT%\refs" mkdir "%ROOT%\refs"
copy /y "%SRC%swyf_voice_server.py" "%ROOT%\" >nul || goto :fail
xcopy /y /q "%SRC%refs\*" "%ROOT%\refs\" >nul || goto :fail
"%PY%" "%ROOT%\swyf_voice_server.py" --say th_pa_buaphan "สวัสดีค่ะ ป้าบัวผันพูดอยู่เด้อ" || goto :fail

> "%MODDIR%\local_voice.txt" echo # เสียงโลคอลของม็อดภาษาไทย SWYF (เขียนโดยตัวติดตั้ง)
>> "%MODDIR%\local_voice.txt" echo python=%PYW%
>> "%MODDIR%\local_voice.txt" echo script=%ROOT%\swyf_voice_server.py
echo.
echo ติดตั้งเสร็จแล้ว กลับไปที่หน้าต่างม็อด ติ๊ก เสียงโลคอล แล้วกด บันทึก
pause
exit /b 0

:nomod
echo เปิดไฟล์นี้จาก ThaiModLauncher.exe เท่านั้น
pause
exit /b 1

:fail
echo.
echo ติดตั้งไม่สำเร็จ ถ่ายรูปหน้าต่างนี้ส่งให้ผู้ทำม็อดดู
pause
exit /b 1
