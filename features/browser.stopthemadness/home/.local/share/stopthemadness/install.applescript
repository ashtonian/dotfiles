-- Use the browser's own installer and the standard macOS folder chooser.
use framework "Foundation"
use scripting additions

on pageIn(w)
    tell application "System Events"
        repeat with itemRef in (entire contents of w)
            if role of itemRef is "AXWebArea" then
                try
                    set pageURL to value of attribute "AXURL" of itemRef as text
                    if pageURL is in {"brave://extensions/", "chrome://extensions/"} then return contents of itemRef
                end try
            end if
        end repeat
    end tell
    return missing value
end pageIn

on controlWithin(container, roles, labelText)
    tell application "System Events"
        repeat with itemRef in (entire contents of container)
            if role of itemRef is in roles then
                repeat with attrName in {"AXTitle", "AXDescription", "AXValue"}
                    try
                        if (value of attribute (contents of attrName) of itemRef as text) is labelText then return contents of itemRef
                    end try
                end repeat
            end if
        end repeat
    end tell
    return missing value
end controlWithin

on developerToggle(pageRef)
    set toggleRoles to {"AXCheckBox", "AXSwitch"}
    set toggle to my controlWithin(pageRef, toggleRoles, "Developer mode")
    if toggle is not missing value then return toggle
    -- Brave labels the group around its switch in some releases.
    set toggleGroup to my controlWithin(pageRef, {"AXGroup", "AXGenericElement"}, "Developer mode")
    if toggleGroup is missing value then return missing value
    tell application "System Events"
        repeat with child in (entire contents of toggleGroup)
            if role of child is in toggleRoles then return contents of child
        end repeat
    end tell
    return missing value
end developerToggle

on requireFront(p)
    tell application "System Events"
        if not (frontmost of p) then error "The browser lost focus. Bring it forward and rerun."
    end tell
end requireFront

on waitForPage(p)
    set deadline to (current date) + 12
    repeat until (current date) > deadline
        tell application "System Events"
            if (exists front window of p) and (frontmost of p) then
                set w to front window of p
                set pageRef to my pageIn(w)
                if pageRef is not missing value then return {w, pageRef}
            end if
        end tell
        delay 0.2
    end repeat
    error "Could not find the browser's frontmost extensions page."
end waitForPage

on folderSheet(w)
    tell application "System Events"
        if not (exists sheet 1 of w) then return missing value
        set panel to sheet 1 of w
        try
            set accept to value of attribute "AXDefaultButton" of panel
            if name of accept is in {"Open", "Select", "Choose", "Select Folder"} then return panel
        end try
    end tell
    return missing value
end folderSheet

on showsVendorFolder(panel, sourcePath, sourceURL)
    if (my controlWithin(panel, {"AXPopUpButton", "AXMenuButton"}, "chromium")) is not missing value then return true
    tell application "System Events"
        set exactPaths to {sourcePath, sourcePath & "/", sourceURL, sourceURL & "/"}
        try
            if (value of attribute "AXDocument" of panel as text) is in exactPaths then return true
        end try
        repeat with itemRef in (entire contents of panel)
            try
                if (value of attribute "AXSelected" of itemRef) is true then
                    if (value of attribute "AXURL" of itemRef as text) is in exactPaths then return true
                end if
            end try
        end repeat
    end tell
    return false
end showsVendorFolder

on run argv
    set {bundleID} to argv
    if bundleID is not in {"com.brave.Browser", "com.google.Chrome"} then error "Unsupported browser."
    set sourcePath to "/Applications/StopTheMadness Pro.app/Contents/MacOS/StopTheMadness Chrome.app/Contents/Resources/chromium"
    set sourceURL to ((current application's NSURL's fileURLWithPath:sourcePath isDirectory:false)'s absoluteString()) as text
    tell application "System Events"
        set deadline to (current date) + 10
        repeat
            set browsers to application processes whose bundle identifier is bundleID
            if (count browsers) > 0 then exit repeat
            if (current date) > deadline then error "The browser did not start."
            delay 0.2
        end repeat
        set p to item 1 of browsers
        try
            set value of attribute "AXEnhancedUserInterface" of p to true
        end try
        set {w, pageRef} to my waitForPage(p)
        set toggle to my developerToggle(pageRef)
        if toggle is missing value then error "Developer mode control unavailable. The installer expects an English browser UI."
        if (value of toggle as integer) is 0 then
            if not (enabled of toggle) then error "Developer mode is disabled by browser policy."
            perform action "AXPress" of toggle
        end if
        set deadline to (current date) + 8
        set loadButton to missing value
        repeat until (current date) > deadline
            set loadButton to my controlWithin(pageRef, {"AXButton"}, "Load unpacked")
            if loadButton is not missing value then exit repeat
            delay 0.2
        end repeat
        if loadButton is missing value then error "Load unpacked is unavailable on the extensions page."
        my requireFront(p)
        perform action "AXPress" of loadButton
        set deadline to (current date) + 10
        set panel to missing value
        repeat until (current date) > deadline
            set panel to my folderSheet(w)
            if panel is not missing value then exit repeat
            delay 0.2
        end repeat
        if panel is missing value then error "The browser did not present its extension folder chooser."
        my requireFront(p)
        tell p to keystroke "g" using {command down, shift down}
        set deadline to (current date) + 8
        set pathField to missing value
        repeat until (current date) > deadline
            set hasPathPrompt to exists sheet 1 of panel
            if not hasPathPrompt then set hasPathPrompt to (my controlWithin(w, {"AXSheet", "AXStaticText"}, "Go to Folder")) is not missing value
            if hasPathPrompt then
                set candidate to value of attribute "AXFocusedUIElement" of p
                if (role of candidate) is in {"AXTextField", "AXComboBox"} then
                    set pathField to candidate
                    exit repeat
                end if
            end if
            delay 0.2
        end repeat
        if pathField is missing value then error "Go to Folder did not focus a path field."
        my requireFront(p)
        tell p to keystroke "a" using command down
        tell p to keystroke sourcePath
        if (value of pathField as text) is not sourcePath then error "The folder chooser did not receive the vendor path."
        my requireFront(p)
        tell p to key code 36
        set deadline to (current date) + 8
        repeat
            set panel to my folderSheet(w)
            if panel is not missing value then
                if not (exists sheet 1 of panel) then
                    if (my showsVendorFolder(panel, sourcePath, sourceURL)) then exit repeat
                end if
            end if
            if (current date) > deadline then error "Could not verify the selected chromium folder. Inspect the chooser."
            delay 0.2
        end repeat
        my requireFront(p)
        set accept to value of attribute "AXDefaultButton" of panel
        perform action "AXPress" of accept
    end tell
end run
