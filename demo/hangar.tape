# Terminal demo of Hangar. Record with: vhs demo/hangar.tape
# Needs demo/env.local.sh (not committed): API key, wrappers, prompt.
Output demo/hangar-demo.mp4
Output demo/frames/
Output demo/hangar-demo.gif

Set Shell zsh
Set FontFamily "Menlo"
Set FontSize 17
Set Width 1400
Set Height 860
Set Padding 28
Set TypingSpeed 45ms
Set Theme { "name": "Hangar", "background": "#0a0c14", "foreground": "#e8e4dc", "cursor": "#ff8a2a", "selection": "#2f55ff", "black": "#0a0c14", "red": "#ff6e64", "green": "#50dc82", "yellow": "#ffb347", "blue": "#6084ff", "magenta": "#c38cff", "cyan": "#5ad2ff", "white": "#e8e4dc", "brightBlack": "#6b6f7e", "brightRed": "#ff6e64", "brightGreen": "#50dc82", "brightYellow": "#ffb347", "brightBlue": "#7896ff", "brightMagenta": "#c38cff", "brightCyan": "#5ad2ff", "brightWhite": "#ffffff" }

Hide
Type "source demo/env.local.sh"
Enter
Sleep 3s
Type "clear"
Enter
Sleep 1s
Show

Sleep 800ms
Type "# Give your coding agent its own disposable Linux machine, hosted in Europe."
Sleep 600ms
Enter
Type "npx @gethangar/mcp"
Sleep 400ms
Enter
Wait+Screen@60s /API key/
Sleep 1.8s
Enter
Wait+Screen@30s /Where should your agent/
Sleep 2s
Enter
Wait+Screen@10s /Tools your agent may use/
Sleep 1.8s
Enter
Sleep 1.2s
Enter
Sleep 1.2s
Enter
Wait+Screen@10s /Write the configuration/
Sleep 1.2s
Enter
Wait+Screen@10s /test flight/
Sleep 1.2s
Enter
Wait+Screen@60s /Cleared for take-off/
Sleep 4s

Type "clear"
Enter
Sleep 500ms
Type "# Now the agent uses it. Real session, real VM, nothing kept afterwards."
Enter
Sleep 400ms
Type 'claude -p "Spin up a Hangar VM with internet, clone github.com/pallets/itsdangerous, install it with pytest and freezegun, run the tests. Then destroy the VM."'
Sleep 600ms
Enter
Wait+Screen@240s /session finished/
Sleep 5s

Hide
Type "clear && hangar_end"
Enter
Sleep 1s
Show
Sleep 6s
