directories = []
items = []
contents = []
resolved = []


def addDirectoryItems(handle, entries):
    items.append((handle, list(entries)))
    return True


def endOfDirectory(handle, succeeded=True, updateListing=False, cacheToDisc=True):
    directories.append((handle, succeeded, updateListing, cacheToDisc))


def setContent(handle, content):
    contents.append((handle, content))


def setResolvedUrl(handle, succeeded, listitem):
    resolved.append((handle, succeeded, listitem))
