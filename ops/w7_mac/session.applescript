-- Existing, already-running Chrome only. No cookie or account values leave the browser.
on run argv
    if application "Google Chrome" is not running then return "JYGS_BROWSER_OFF"
    set target to item 1 of argv
    tell application "Google Chrome"
        set w to first window whose mode is "normal"
        set wid to id of w
        set originalId to id of active tab of w
        set tid to id of (make new tab at end of tabs of w with properties {URL:target})
        set answer to "JYGS_NO_DATA"
        try
            repeat 34 times
                delay 0.7
                set ownedTab to tab id tid of window id wid
                if URL of ownedTab is not target then exit repeat
                set answer to execute ownedTab javascript (item 2 of argv)
                if answer begins with "{" or answer begins with "[" or answer is "GUEST_FAILED" then exit repeat
                if answer is "JYGS_AUTH_401" then exit repeat
            end repeat
        on error number n
            set answer to "JYGS_BROWSER_ERROR_" & n
        end try
        if exists window id wid then
            if exists tab id tid of window id wid then close tab id tid of window id wid
            repeat with i from 1 to count of tabs of window id wid
                if id of tab i of window id wid is originalId then
                    set active tab index of window id wid to i
                    exit repeat
                end if
            end repeat
        end if
        return answer
    end tell
end run
