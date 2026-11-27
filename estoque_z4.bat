@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Estoque Z4 - Tiny

where pythonw >nul 2>nul && ( start "" pythonw "estoque_z4.py" & goto :fim )
where pyw >nul 2>nul && ( start "" pyw "estoque_z4.py" & goto :fim )
where python >nul 2>nul && ( python "estoque_z4.py" & goto :fim )
where py >nul 2>nul && ( py "estoque_z4.py" & goto :fim )

echo Python nao encontrado. Instale em https://www.python.org/downloads/ (marque "Add Python to PATH").
pause
:fim
