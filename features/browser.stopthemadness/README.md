# StopTheMadness Pro on macOS

Enable `browser.stopthemadness` in the machine's `[features].enable` list and run `dotfiles apply`. The feature uses the App Store copy in `/Applications`, supplied by `brew.mas`. Set it per machine to choose which Macs receive browser integration. It requires no administrator privileges.

## Browser installation

- **Firefox** installs the signed XPI from the Mac app at its next start, including in new profiles. A Firefox update or App Store update keeps the same source path. Firefox's `normal_installed` policy allows you to disable the add-on. Check `about:policies#active` for its install URL and `about:addons` for the extension. The Firefox hook leaves externally managed policies and conflicting user extension policies to their owner.
- **Brave and Google Chrome** share the native messaging manifest. Run `stopthemadness-setup brave` or `stopthemadness-setup chrome` from a terminal on the unlocked Mac. The command verifies the App Store bundle, opens the last-used profile's extensions page, turns on Developer mode, selects the vendor's bundled directory with **Load unpacked**, and checks that the profile saved an enabled installation. Use `stopthemadness-setup brave --check` to verify the registration without opening the browser. To set up another profile, switch to it first.

  Setup uses the English browser UI and macOS System Events. Allow the terminal you run it from under **System Settings → Privacy & Security → Accessibility** and allow it to control **System Events** if macOS asks. Accessibility lets that terminal operate other apps, so you can revoke it after installation. Leave the browser in front while the folder chooser is open. If folder verification fails, the installer leaves the chooser open for inspection. Developer mode remains on. Unattended dotfiles sync does not drive the desktop.

- **Safari** includes the extension with the Mac app. Enable StopTheMadness Pro under **Safari → Settings → Extensions** and grant it access to the websites you want protected.

## Copy, paste and image saving

In the extension popup, select **My default options for all websites**. Enable **Protect copy, cut, and paste**, **Protect text selection**, **Protect contextual menus**, and **Protect drag and drop**. Leave **Only with ⌥ key** unchecked for ordinary right-click. An ordinary image then exposes the browser's **Save Image As** command. When a site puts a transparent layer over its images, select that site in the popup and enable **Bring images to the front**. Applying that option everywhere can put images over buttons. **Protect multi-line text editing** also covers rich text editors and textareas, where overriding paste can interfere with the editor's formatting.

These controls live in the vendor's extension popup. Dotfiles installs the integration without replacing site exceptions or changing iCloud sync. The app supports manual JSON settings import and export. [Website options](https://underpassapp.com/StopTheMadness/Pro/Docs/WebsiteOptions.html) · [Settings files](https://underpassapp.com/StopTheMadness/Pro/Docs/Export.html)

## Operation and removal

`dotfiles apply --dry-run` shows pending native host files and Firefox policy changes. A browser must be restarted if it was already running when its policy changed. Firefox's hook owns one flattened `ExtensionSettings` key, and enables user policies only when necessary. Up to two marker files in the dotfiles state directory record which preferences the hook created. Disabling the feature and applying removes its managed host files and releases its Firefox policy. Firefox may keep an already-installed add-on as user-removable. Remove the extension in the browser to finish uninstalling it.

The native host manifests allow only the signed Firefox add-on ID and the Chromium extension ID derived from the bundled unpacked directory's absolute path. Dotfiles never copies the paid extension into the repository.

[Vendor Chromium installation](https://underpassapp.com/StopTheMadness/Pro/Docs/Enable/Chrome/Enable.html) · [Vendor Firefox installation](https://underpassapp.com/StopTheMadness/Pro/Docs/Enable/Firefox/Enable.html) · [Mozilla extension policy](https://firefox-admin-docs.mozilla.org/reference/policies/extensionsettings/)
