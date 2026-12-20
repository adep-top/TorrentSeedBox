#---------------------------------------------------------------------------------
# TorrentSeedBox 设备端 Agent
#
# 复用 TorrentShopNX 的安装核心（placeholder → ncm register → cnmt → ns 记录），
# 只用它的 installer / datasource / buffer / utils 子集，不链接 borealis UI。
#---------------------------------------------------------------------------------
ifeq ($(strip $(DEVKITPRO)),)
$(error "Please set DEVKITPRO in your environment. export DEVKITPRO=<path to>/devkitpro")
endif

TOPDIR ?= $(CURDIR)
include $(DEVKITPRO)/libnx/switch_rules

TARGET      :=  tseed-agent
APP_TITLE   :=  TorrentSeedBox Agent
APP_AUTHOR  :=  TorrentSeedBox
APP_VERSION :=  0.1
BUILD       :=  build
SOURCES     :=  source
INCLUDES    :=  source
ROMFS       :=

TSNX_ROOT   ?=  $(TOPDIR)/../works/TorrentShopNX
TSNX_SRC    :=  $(TSNX_ROOT)/source
TSNX_INC    :=  $(TSNX_ROOT)/include

TSNX_CPP    :=  $(TSNX_SRC)/installer/hybrid_nsp_installer.cpp \
                $(TSNX_SRC)/installer/ncm_installer.cpp \
                $(TSNX_SRC)/installer/cnmt_parser.cpp \
                $(TSNX_SRC)/installer/nsp_header.cpp \
                $(TSNX_SRC)/installer/xci_header.cpp \
                $(TSNX_SRC)/installer/ncz_parser.cpp \
                $(TSNX_SRC)/installer/nexus_usb_client.cpp \
                $(TSNX_SRC)/installer/ticket_installer.cpp \
                $(TSNX_SRC)/installer/ns_ext.cpp \
                $(TSNX_SRC)/buffer/ring_buffer.cpp \
                $(TSNX_SRC)/datasource/file_data_source.cpp \
                $(TSNX_SRC)/utils/log.cpp \
                $(TSNX_SRC)/engine/engine_log.c \
                $(TSNX_SRC)/utils/nacp_text.cpp

ARCH    :=  -march=armv8-a+crc+crypto -mtune=cortex-a57 -mtp=soft -fPIE

CFLAGS  :=  -g -Wall -O2 -ffunction-sections -fdata-sections $(ARCH) $(DEFINES) \
            -D__SWITCH__ -DHAVE_LIBNX -DSWITCH \
            -include $(TSNX_INC)/switch_posix_compat.h
CFLAGS  +=  -I$(TOPDIR) $(INCLUDE) -I$(TSNX_SRC) -I$(TSNX_INC) \
            -I$(TOPDIR)/../works/_external/borealis/library/include \
            -I$(TSNX_SRC)/installer -I$(TSNX_SRC)/datasource \
            -I$(TSNX_SRC)/buffer -I$(TSNX_SRC)/utils -I$(TSNX_SRC)/net -I$(TSNX_SRC)/engine

CXXFLAGS :=  $(CFLAGS) -std=gnu++20 -fexceptions -Wno-deprecated -Wno-unused-parameter
LDFLAGS  :=  -specs=$(DEVKITPRO)/libnx/switch.specs -g $(ARCH) \
             -Wl,-Map,$(notdir $*.map)

# libcurl 走 portlibs 里的 switch-curl，它链的是 mbedtls，所以三个 mbedtls 静态库要一起带上。
LIBS    :=  -lcurl -lmbedtls -lmbedx509 -lmbedcrypto -lz -lzstd -lnx -lm

LIBDIRS +=  $(PORTLIBS) $(LIBNX)

ifneq ($(BUILD),$(notdir $(CURDIR)))

export OUTPUT := $(CURDIR)/$(TARGET)
export TOPDIR := $(CURDIR)
export VPATH := $(foreach dir,$(SOURCES),$(CURDIR)/$(dir))
export DEPSDIR := $(CURDIR)/$(BUILD)

CFILES   := $(foreach dir,$(SOURCES),$(notdir $(wildcard $(dir)/*.c)))
CPPFILES := $(foreach dir,$(SOURCES),$(notdir $(wildcard $(dir)/*.cpp)))
SFILES   := $(foreach dir,$(SOURCES),$(notdir $(wildcard $(dir)/*.s)))
EXTRA_CPP := $(notdir $(TSNX_CPP))
EXTRA_OBJ := $(patsubst %.cpp,%.o,$(filter %.cpp,$(EXTRA_CPP))) $(patsubst %.c,%.o,$(filter %.c,$(EXTRA_CPP)))

export OFILES := $(CPPFILES:.cpp=.o) $(CFILES:.c=.o) $(SFILES:.s=.o) \
                 $(EXTRA_OBJ)
export INCLUDE := $(foreach dir,$(INCLUDES),-I$(CURDIR)/$(dir)) \
                  $(foreach dir,$(LIBDIRS),-I$(dir)/include) \
                  -I$(CURDIR)/$(BUILD)
export LIBPATHS := $(foreach dir,$(LIBDIRS),-L$(dir)/lib)

export LD := $(CXX)

.PHONY: $(BUILD) clean all __tsnx

all: $(BUILD)

__tsnx:
	@rm -rf $(CURDIR)/__tsnx
	@mkdir -p $(CURDIR)/__tsnx
	@for f in $(TSNX_CPP); do cp "$$f" "$(CURDIR)/__tsnx/$$(basename $$f)"; done
	@python3 $(CURDIR)/tools/patch_tsnx.py $(CURDIR)/__tsnx

$(BUILD): __tsnx
	@[ -d $@ ] || mkdir -p $@
	@$(MAKE) --no-print-directory -C $(BUILD) -f $(CURDIR)/Makefile

clean:
	@rm -rf $(BUILD) $(TARGET).nro $(TARGET).elf $(TARGET).nacp __tsnx

else

DEPENDS := $(OFILES:.o=.d)
export VPATH += $(CURDIR)/../__tsnx

$(OUTPUT).nro : $(OUTPUT).elf

$(OUTPUT).elf : $(OFILES)

-include $(DEPENDS)

endif
