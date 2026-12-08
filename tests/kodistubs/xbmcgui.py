notifications = []
questions = []
answer = False
NOTIFICATION_ERROR = "error"
NOTIFICATION_INFO = "info"
INPUT_ALPHANUM = 0
ALPHANUM_HIDE_INPUT = 2
inputs = []
input_values = []
selections = []
selected = -1
progress = []
canceled = False


class DialogProgress:
    def create(self, heading, message):
        progress.append("create")

    def update(self, percent):
        progress.append(percent)

    def iscanceled(self):
        return canceled

    def close(self):
        progress.append("close")


class Dialog:
    def input(self, heading, defaultt="", type=INPUT_ALPHANUM, option=0):
        inputs.append((heading, defaultt, type, option))
        return input_values.pop(0)

    def select(self, heading, labels):
        selections.append((heading, labels))
        return selected

    def notification(self, heading, message, icon):
        notifications.append((heading, message, icon))

    def yesno(self, heading, message):
        questions.append((heading, message))
        return answer


class InfoTagVideo:
    def __init__(self):
        self.title = self.media_type = self.plot = None

    def setTitle(self, title):
        self.title = title

    def setMediaType(self, media_type):
        self.media_type = media_type

    def setPlot(self, plot):
        self.plot = plot


class ListItem:
    def __init__(self, label="", *, path="", offscreen=False):
        self.label = label
        self.path = path
        self.offscreen = offscreen
        self.art = {}
        self.properties = {}
        self.mime_type = self.content_lookup = None
        self.video_info = InfoTagVideo()

    def setArt(self, art):
        self.art.update(art)

    def setProperty(self, name, value):
        self.properties[name] = value

    def getVideoInfoTag(self):
        return self.video_info

    def setMimeType(self, mime_type):
        self.mime_type = mime_type

    def setContentLookup(self, enabled):
        self.content_lookup = enabled
