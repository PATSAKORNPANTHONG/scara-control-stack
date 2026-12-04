################################################################################
# \file Makefile
# \version 1.0
#
# \brief
# Makefile for configuring the Cortex-M33 core project
#
################################################################################
# \copyright
# (c) 2023-2026, Infineon Technologies AG, or an affiliate of Infineon
# Technologies AG.  SPDX-License-Identifier: Apache-2.0
# 
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
# 
#     http://www.apache.org/licenses/LICENSE-2.0
# 
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
################################################################################

include ../common.mk

################################################################################
# Basic Configuration
################################################################################

# Name of application (used to derive name of final linked file).
#
# If APPNAME is edited, ensure to update or regenerate launch
# configurations for your IDE.
APPNAME=proj_cm33_ns

# If set to "true" or "1", display full command-lines when building.
VERBOSE=


################################################################################
# Advanced Configuration
################################################################################

# Enable optional code that is ordinarily disabled by default.
#
# Available components depend on the specific targeted hardware and firmware
# in use. In general, if you have
#
#    COMPONENTS=foo bar
#
# ... then code in directories named COMPONENT_foo and COMPONENT_bar will be
# added to the build
#
COMPONENTS+=FREERTOS RTOS_AWARE

# Like COMPONENTS, but disable optional code that was enabled by default.
DISABLE_COMPONENTS=

CORE=CM33
CORE_NAME=CM33_0

# By default the build system automatically looks in the Makefile's directory
# tree for source code and builds it. The SOURCES variable can be used to
# manually add source code to the build process from a location not searched
# by default, or otherwise not found by the build system.
SOURCES+=

# Like SOURCES, but for include directories. Value should be paths to
# directories (without a leading -I).
INCLUDES+=app board config diagnostics drivers/i2c drivers/pulse drivers/spi drivers/uart devices/i2c devices/ethernet protocols/modbus services ../shared

# Add additional defines to the build process (without a leading -D).
DEFINES+=CY_RETARGET_IO_CONVERT_LF_TO_CRLF CY_RTOS_AWARE GATEWAY_USE_FREERTOS

# Optional W5500 SPI commissioning stress. The normal image uses zero reads;
# this example performs 100000 VERSIONR reads before sockets are opened:
#   make build W5500_VERSION_STRESS_READS=100000
W5500_VERSION_STRESS_READS?=0
# Enable event-oriented W5500/Modbus diagnostics for this commissioning build.
# Logs include socket close/restart causes, PLC watchdog disconnects, and a
# one-second request-gap summary; they do not print every Modbus frame.
W5500_DIAGNOSTICS?=1
DEFINES+=GATEWAY_W5500_DIAGNOSTICS=$(W5500_DIAGNOSTICS)U
ifneq ($(W5500_VERSION_STRESS_READS),0)
DEFINES+=GATEWAY_W5500_VERSION_STRESS_READS=$(W5500_VERSION_STRESS_READS)U
endif

# Build the CM33 application as a dedicated USB-RS485 electrical/link test.
# This is intentionally opt-in so the normal gateway image is unchanged:
#   make build RS485_ECHO_TEST=1
RS485_ECHO_TEST?=0
ifeq ($(RS485_ECHO_TEST),1)
DEFINES+=GATEWAY_RS485_ECHO_TEST
endif

# Build an interactive MKS Modbus-RTU commissioning image.  A host tool sends
# a text RUN command through the KitProg3 debug UART; the PSoC then executes
# the same enable -> timed-speed -> stop sequence on its own RS-485 port:
#   make build MKS_SERIAL_INJECT_TEST=1
MKS_SERIAL_INJECT_TEST?=0
ifeq ($(MKS_SERIAL_INJECT_TEST),1)
DEFINES+=GATEWAY_MKS_SERIAL_INJECT_TEST
endif

# After one successful, read-only MKS status probe, perform exactly one
# bounded Unit-2 CCW motion test.  It is meaningful only with the MKS serial
# commissioning image above.
MKS_AUTO_MOTION_TEST?=0
ifeq ($(MKS_AUTO_MOTION_TEST),1)
DEFINES+=GATEWAY_MKS_AUTO_MOTION_TEST
endif

# One-shot end-to-end absolute-position exercise without CODESYS/HMI. It
# reads each drive's encoder for diagnostics, commands absolute coordinate
# 1000, waits for the bounded move to finish, then commands absolute 0.
# Units 1, 2 and 3 run sequentially in a loop:
#   make build MKS_AUTO_ABSOLUTE_TEST=1
MKS_AUTO_ABSOLUTE_TEST?=0
ifeq ($(MKS_AUTO_ABSOLUTE_TEST),1)
DEFINES+=GATEWAY_MKS_SERIAL_INJECT_TEST
DEFINES+=GATEWAY_MKS_AUTO_ABSOLUTE_TEST
endif

# Read-only PSoC RS-485 encoder check.  It cycles FC04/0x0031 (three
# registers, signed 48-bit cumulative coordinate) across MKS Units 1..3.
# No enable, home, zero, or motion command is emitted in this mode.
MKS_ENCODER_READ_TEST?=0
ifeq ($(MKS_ENCODER_READ_TEST),1)
DEFINES+=GATEWAY_MKS_ENCODER_READ_TEST
endif

# Build an isolated INA226 CH1 diagnostic image. Only the debug UART, SysTick,
# field-I2C transport and INA226 codec run in this mode:
#   make build INA226_SERIAL_TEST=1
INA226_SERIAL_TEST?=0
ifeq ($(INA226_SERIAL_TEST),1)
DEFINES+=GATEWAY_INA226_SERIAL_TEST
endif

# Build an isolated MCP4728 AO1/AO2 voltage-step diagnostic image:
#   make build AO12_SERIAL_TEST=1
AO12_SERIAL_TEST?=0
ifeq ($(AO12_SERIAL_TEST),1)
DEFINES+=GATEWAY_AO12_SERIAL_TEST
endif

# Build an isolated PULSE1 SG90/RC-servo sweep. The image bypasses CODESYS,
# Modbus, W5500 and FreeRTOS tasks and drives TCPWM directly:
#   make build SG90_SERIAL_TEST=1
SG90_SERIAL_TEST?=0
MG90S_TEST?=0
ifeq ($(MG90S_TEST),1)
DEFINES+=GATEWAY_MG90S_TEST
endif
ifeq ($(SG90_SERIAL_TEST),1)
DEFINES+=GATEWAY_SG90_SERIAL_TEST
endif

# Build an isolated SG90 continuous-rotation, time-based test:
#   make build SG90_CONTINUOUS_TEST=1
SG90_CONTINUOUS_TEST?=0
ifeq ($(SG90_CONTINUOUS_TEST),1)
DEFINES+=GATEWAY_SG90_CONTINUOUS_TEST
endif

# Build an isolated 2 Hz PULSE1 GPIO blink. This verifies the complete
# P16.4 -> ISO6740 -> TPL7407 -> field-terminal path without TCPWM:
#   make build PULSE1_2HZ_TEST=1
PULSE1_2HZ_TEST?=0
PULSE1_DC_TEST?=0
PULSE2_DC_TEST?=0
ifeq ($(PULSE2_DC_TEST),1)
DEFINES+=GATEWAY_PULSE1_2HZ_TEST GATEWAY_PULSE1_DC_TEST GATEWAY_PULSE2_DC_TEST
endif
ifeq ($(PULSE1_DC_TEST),1)
DEFINES+=GATEWAY_PULSE1_2HZ_TEST GATEWAY_PULSE1_DC_TEST
endif
ifeq ($(PULSE1_2HZ_TEST),1)
DEFINES+=GATEWAY_PULSE1_2HZ_TEST
endif

ifneq ($(filter 1,$(RS485_ECHO_TEST) $(MKS_SERIAL_INJECT_TEST) $(MKS_AUTO_ABSOLUTE_TEST) $(INA226_SERIAL_TEST) $(AO12_SERIAL_TEST) $(SG90_SERIAL_TEST) $(SG90_CONTINUOUS_TEST) $(PULSE1_2HZ_TEST) $(MG90S_TEST) $(PULSE1_DC_TEST) $(PULSE2_DC_TEST)),)
ifneq ($(words $(filter 1,$(RS485_ECHO_TEST) $(MKS_SERIAL_INJECT_TEST) $(MKS_AUTO_ABSOLUTE_TEST) $(INA226_SERIAL_TEST) $(AO12_SERIAL_TEST) $(SG90_SERIAL_TEST) $(SG90_CONTINUOUS_TEST) $(PULSE1_2HZ_TEST) $(MG90S_TEST) $(PULSE1_DC_TEST) $(PULSE2_DC_TEST))),1)
$(error Enable only one standalone diagnostic test at a time)
endif
endif
ifeq ($(RS485_ECHO_TEST)$(INA226_SERIAL_TEST),11)
$(error RS485_ECHO_TEST and INA226_SERIAL_TEST cannot be enabled together)
endif
ifeq ($(RS485_ECHO_TEST)$(AO12_SERIAL_TEST),11)
$(error RS485_ECHO_TEST and AO12_SERIAL_TEST cannot be enabled together)
endif
ifeq ($(INA226_SERIAL_TEST)$(AO12_SERIAL_TEST),11)
$(error INA226_SERIAL_TEST and AO12_SERIAL_TEST cannot be enabled together)
endif

# Select softfp or hardfp floating point. Default is softfp.
VFP_SELECT+=

# Additional / custom C compiler flags.
#
# NOTE: Includes and defines should use the INCLUDES and DEFINES variable
# above.
CFLAGS+=

# Additional / custom C++ compiler flags.
#
# NOTE: Includes and defines should use the INCLUDES and DEFINES variable
# above.
CXXFLAGS+=

# Additional / custom assembler flags.
#
# NOTE: Includes and defines should use the INCLUDES and DEFINES variable
# above.
ASFLAGS+=

# Additional / custom linker flags.
LDFLAGS+=

# Additional / custom libraries to link in to the application.
LDLIBS+=

# Path to the linker script to use (if empty, use the default linker script).
LINKER_SCRIPT=

# Custom pre-build commands to run.
PREBUILD=

# Custom post-build commands to run.
POSTBUILD=

################################################################################
# Paths
################################################################################

# Relative path to the project directory (default is the Makefile's directory).
#
# This controls where automatic source code discovery looks for code.
CY_APP_PATH=

# Relative path to the shared repo location.
#
# All .mtb files have the format, <URI>#<COMMIT>#<LOCATION>. If the <LOCATION> 
# field begins with $$ASSET_REPO$$, then the repo is deposited in the path 
# specified by the CY_GETLIBS_SHARED_PATH variable. The default location is one 
# directory level above the current app directory.
# This is used with CY_GETLIBS_SHARED_NAME variable, which specifies the 
# directory name.
CY_GETLIBS_SHARED_PATH=../..

# Directory name of the shared repo location.
#
CY_GETLIBS_SHARED_NAME=mtb_shared

include $(CY_TOOLS_DIR)/make/start.mk
