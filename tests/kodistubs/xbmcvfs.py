PROFILE = "/fake/addon_data/plugin.video.cdntv/"
directories = []


def translatePath(path):
    assert path.startswith("special://profile/addon_data/")
    prefix = "special://profile/addon_data/plugin.video.cdntv/"
    if path.startswith(prefix):
        return PROFILE + path[len(prefix):]
    return path.replace("special://profile/addon_data/", "/fake/addon_data/", 1)


def mkdirs(path):
    directories.append(path)
    return True
