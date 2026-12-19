@echo off
rem pushd so the tests can import session_manager from this folder
pushd "%~dp0"
python -m unittest -v test_session_manager
if errorlevel 1 (
    echo.
    echo Tests failed - not starting SessionManager.
    popd
    pause
    exit /b 1
)
popd
python "%~dp0session_manager.py"
pause
