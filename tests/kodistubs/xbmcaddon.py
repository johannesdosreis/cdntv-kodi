class Addon:
    def __init__(self):
        self.settings = {
            "username": "fake-account",
            "password": "fake-password",
            "base_url": "https://example.invalid",
            "provider_host": "",
            "provider_name": "",
            "use_http": False,
            "use_isa": True,
            "show_guide": False,
            "pvr_enabled": True,
            "epg_days": 3,
        }
        self.settings_opened = 0
        self.writes = []

    def setSettingString(self, setting_id, value):
        self.settings[setting_id] = value
        self.writes.append((setting_id, value))
        return True

    def setSettingBool(self, setting_id, value):
        return self.setSettingString(setting_id, value)

    def getSettingInt(self, setting_id):
        return self.settings[setting_id]

    def getSettingString(self, setting_id):
        return self.settings[setting_id]

    def getSettingBool(self, setting_id):
        return self.settings[setting_id]

    def getAddonInfo(self, key):
        return {"profile": "special://profile/addon_data/plugin.video.cdntv/"}[key]

    def getLocalizedString(self, string_id):
        return {
            30025: "Provedor: {provider}",
            30006: "Todos os canais",
            30008: "Usuário ou senha inválidos",
            30013: "Agora: {title}",
            30014: "A seguir: {title}",
        }.get(string_id, str(string_id))

    def openSettings(self):
        self.settings_opened += 1
