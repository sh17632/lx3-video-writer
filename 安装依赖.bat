@echo off
chcp 65001 >nul
echo 正在安装运行所需的 Python 包...
python -m pip install --upgrade pillow imageio-ffmpeg tkinterdnd2
echo.
echo 完成。现在可以双击 "启动 LX3 Writer.bat"。
pause
