ARCHS = arm64
TARGET = iphone:clang:latest:15.0
INSTALL_TARGET_PROCESSES = Instagram
include $(THEOS)/makefiles/common.mk
TWEAK_NAME = InstaFirstMessage
InstaFirstMessage_FILES = Tweak.m
InstaFirstMessage_CFLAGS = -fobjc-arc
InstaFirstMessage_FRAMEWORKS = UIKit Foundation QuartzCore CoreGraphics
include $(THEOS_MAKE_PATH)/tweak.mk
