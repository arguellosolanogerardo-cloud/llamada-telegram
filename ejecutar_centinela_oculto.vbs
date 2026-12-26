Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "E:\DEVELOPER\AI\FACTORY SOFTWARE\TESTING\bot_llamadas_telegram"
WshShell.Run """E:\DEVELOPER\AI\FACTORY SOFTWARE\TESTING\bot_llamadas_telegram\ejecutar_centinela_interno.bat""", 0, False
