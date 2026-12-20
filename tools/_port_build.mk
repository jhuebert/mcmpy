# Wrapper makefile used by tools/build_image.sh.
#
# BUILD is set here rather than on the make command line so GNU make does not
# export it to child makes.  Otherwise MicroPython's mpy-cross sub-make
# inherits it and writes host objects and generated headers into the
# cross-build tree.

BUILD := $(MCMPY_BUILD_ROOT)
unexport BUILD

include $(MCMPY_PORT_MAKEFILE)
