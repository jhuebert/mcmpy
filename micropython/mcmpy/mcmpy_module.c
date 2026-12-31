/*
 * _mcmpy — MicroPython binding for the mcmpy C kernel.
 *
 * The module is intentionally low-level: the frozen `mcmpy` Python package
 * turns these primitives into decorators, handles, config and async dispatch.
 */
#include "py/runtime.h"
#include "py/obj.h"
#include "py/nlr.h"
#include "py/mphal.h"
#include "py/gc.h"

#include "mcmpy.h"
#include "mcmpy_crypto.h"
#include "mcmpy_radio.h"
#include "mcmpy_radio_loop.h"

#include "extmod/modmachine.h"
#if MICROPY_PY_MACHINE_SPI || MICROPY_PY_MACHINE_SOFTSPI
#define MCMPY_SPI_FASTPATH 1
#endif
#if defined(MCMPY_ESP32) && MICROPY_HW_ESP_USB_SERIAL_JTAG
#include "driver/usb_serial_jtag.h"
#elif defined(MCMPY_ESP32) && MICROPY_HW_USB_CDC
#include "tusb.h"
#endif
#if defined(MCMPY_ESP32)
#include "sdkconfig.h"
#include "esp_pm.h"
#include "esp_rom_sys.h"
#if defined(CONFIG_BT_ENABLED)
#include "esp_bt.h"
#endif
#if defined(CONFIG_BT_NIMBLE_ENABLED)
#include "host/ble_gap.h"
#endif
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#endif

#include <stdlib.h>
#include <string.h>

#include "py/objlist.h"

#define CB_KIND_TX 0
#define CB_KIND_GATE 1
#define CB_KIND_FORWARD 2
#define MCMPY_SLOT_BITS 12
#define MCMPY_SLOT_LIMIT (1u << MCMPY_SLOT_BITS)
#define MCMPY_SLOT_MASK (MCMPY_SLOT_LIMIT - 1u)
#define MCMPY_GEN_BITS (30 - MCMPY_SLOT_BITS)
#define MCMPY_GEN_MASK ((1u << MCMPY_GEN_BITS) - 1u)

MP_REGISTER_ROOT_POINTER(mp_obj_t mpy_cb_table);
MP_REGISTER_ROOT_POINTER(mp_obj_t mpy_radio_spi);
MP_REGISTER_ROOT_POINTER(mp_obj_t mpy_radio_cs);
MP_REGISTER_ROOT_POINTER(mp_obj_t mpy_radio_busy);
MP_REGISTER_ROOT_POINTER(mp_obj_t mpy_radio_reset);
MP_REGISTER_ROOT_POINTER(mp_obj_t mpy_radio_antenna);

typedef struct {
    mcmpy_kernel_t *kernel;
    uint32_t generation;
    uint16_t index;
} mpy_kernel_slot_t;

static mpy_kernel_slot_t **g_slots = NULL;
static size_t g_slot_count = 0;
static size_t g_slot_cap = 0;
static mcmpy_kernel_t *g_kernel = NULL;
static mpy_kernel_slot_t *g_active_slot = NULL;
static mcmpy_sx1262_t g_sx_radio;
static const mcmpy_radio_ops_t *g_radio_ops = NULL;
static void *g_radio_ctx = NULL;
static mcmpy_radio_loop_t g_radio_loop;
static int g_radio_ready = 0;
static int g_hal_error = 0;

static void radio_clear_refs(void);

static mcmpy_kernel_t *require_kernel(void) {
    if (g_kernel == NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("mcmpy kernel not initialized"));
    }
    return g_kernel;
}

static int get_bytes(mp_obj_t obj, const uint8_t **data, size_t *len) {
    mp_buffer_info_t bi;
    if (!mp_get_buffer(obj, &bi, MP_BUFFER_READ)) {
        return -1;
    }
    *data = (const uint8_t *)bi.buf;
    *len = bi.len;
    return 0;
}

static void cb_table_ensure(size_t min_len) {
    if (MP_STATE_VM(mpy_cb_table) == MP_OBJ_NULL) {
        MP_STATE_VM(mpy_cb_table) = mp_obj_new_list(0, NULL);
    }
    size_t len = 0;
    mp_obj_t *items = NULL;
    mp_obj_list_get(MP_STATE_VM(mpy_cb_table), &len, &items);
    while (len < min_len) {
        mp_obj_list_append(MP_STATE_VM(mpy_cb_table), mp_const_none);
        len++;
    }
}

static mp_obj_t cb_table_get(int slot_index, int kind) {
    if (slot_index < 0 || MP_STATE_VM(mpy_cb_table) == MP_OBJ_NULL) {
        return MP_OBJ_NULL;
    }
    size_t len = 0;
    mp_obj_t *items = NULL;
    mp_obj_list_get(MP_STATE_VM(mpy_cb_table), &len, &items);
    size_t idx = (size_t)slot_index * 3 + (size_t)kind;
    if (idx >= len || items[idx] == mp_const_none || items[idx] == MP_OBJ_NULL) {
        return MP_OBJ_NULL;
    }
    return items[idx];
}

static void cb_table_set(int slot_index, int kind, mp_obj_t cb) {
    if (slot_index < 0) {
        return;
    }
    cb_table_ensure((size_t)slot_index * 3 + 3);
    size_t len = 0;
    mp_obj_t *items = NULL;
    mp_obj_list_get(MP_STATE_VM(mpy_cb_table), &len, &items);
    size_t idx = (size_t)slot_index * 3 + (size_t)kind;
    if (idx < len) {
        items[idx] = (cb == MP_OBJ_NULL) ? mp_const_none : cb;
    }
}

static void cb_table_clear(int slot_index) {
    if (slot_index < 0 || MP_STATE_VM(mpy_cb_table) == MP_OBJ_NULL) {
        return;
    }
    size_t len = 0;
    mp_obj_t *items = NULL;
    mp_obj_list_get(MP_STATE_VM(mpy_cb_table), &len, &items);
    size_t base = (size_t)slot_index * 3;
    for (size_t i = base; i < base + 3 && i < len; i++) {
        items[i] = mp_const_none;
    }
}

static int cb_slot_from_ctx(void *ctx) {
    if (!ctx) {
        return -1;
    }
    return ((mpy_kernel_slot_t *)ctx)->index;
}

static void mpy_tx_cb(void *ctx, const uint8_t *frame, size_t len, uint32_t airtime_ms,
                      uint8_t priority) {
    (void)priority;
    int handle = cb_slot_from_ctx(ctx);
    mp_obj_t cb = cb_table_get(handle, CB_KIND_TX);
    if (cb == MP_OBJ_NULL) {
        return;
    }
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t args[2] = {
            mp_obj_new_bytes(frame, len),
            mp_obj_new_int_from_uint(airtime_ms),
        };
        mp_call_function_n_kw(cb, 2, 0, args);
        nlr_pop();
    } else {
        /* Keep the radio/kernel running if an app callback raises. */
    }
}

static int mpy_gate_cb_common(void *ctx, const uint8_t *frame, size_t len, int16_t snr_q4, int16_t rssi,
                              uint8_t route, uint8_t payload_type, uint32_t timestamp_ms, int kind) {
    int handle = cb_slot_from_ctx(ctx);
    mp_obj_t cb = cb_table_get(handle, kind);
    if (cb == MP_OBJ_NULL) {
        return MCMPY_ACTION_PASS;
    }
    int action = MCMPY_ACTION_PASS;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t args[6] = {
            mp_obj_new_bytes(frame, len),
            mp_obj_new_int(snr_q4),
            mp_obj_new_int(rssi),
            mp_obj_new_int(route),
            mp_obj_new_int(payload_type),
            mp_obj_new_int_from_uint(timestamp_ms),
        };
        mp_obj_t res = mp_call_function_n_kw(cb, 6, 0, args);
        if (mp_obj_is_int(res)) {
            action = mp_obj_get_int(res);
        }
        nlr_pop();
    }
    return action == MCMPY_ACTION_DROP ? MCMPY_ACTION_DROP : MCMPY_ACTION_PASS;
}

static int mpy_gate_cb(void *ctx, const uint8_t *frame, size_t len, int16_t snr_q4, int16_t rssi,
                       uint8_t route, uint8_t payload_type, uint32_t timestamp_ms) {
    return mpy_gate_cb_common(ctx, frame, len, snr_q4, rssi, route, payload_type, timestamp_ms,
                              CB_KIND_GATE);
}

static int mpy_forward_gate_cb(void *ctx, const uint8_t *frame, size_t len, int16_t snr_q4, int16_t rssi,
                               uint8_t route, uint8_t payload_type, uint32_t timestamp_ms) {
    return mpy_gate_cb_common(ctx, frame, len, snr_q4, rssi, route, payload_type, timestamp_ms,
                              CB_KIND_FORWARD);
}

static int handle_decode(int handle, uint16_t *slot_index, uint32_t *generation) {
    if (handle < 0) {
        return -1;
    }
    uint32_t raw = (uint32_t)handle;
    uint32_t index = raw & MCMPY_SLOT_MASK;
    uint32_t gen = raw >> MCMPY_SLOT_BITS;
    if (index >= g_slot_count) {
        return -1;
    }
    mpy_kernel_slot_t *slot = g_slots[index];
    if (!slot || !slot->kernel || slot->generation != gen) {
        return -1;
    }
    *slot_index = (uint16_t)index;
    *generation = gen;
    return 0;
}

static int slot_table_reserve(void) {
    if (g_slot_count < g_slot_cap) {
        return 0;
    }
    if (g_slot_count >= MCMPY_SLOT_LIMIT) {
        return -1;
    }
    size_t cap = g_slot_cap ? g_slot_cap * 2 : 4;
    if (cap > MCMPY_SLOT_LIMIT) {
        cap = MCMPY_SLOT_LIMIT;
    }
    mpy_kernel_slot_t **grown = (mpy_kernel_slot_t **)calloc(cap, sizeof(*grown));
    if (!grown) {
        return -1;
    }
    if (g_slot_count) {
        memcpy(grown, g_slots, g_slot_count * sizeof(*grown));
    }
    free(g_slots);
    g_slots = grown;
    g_slot_cap = cap;
    return 0;
}

static int slot_alloc(mcmpy_kernel_t *kernel, mpy_kernel_slot_t **slot_out, int *handle_out) {
    size_t index = g_slot_count;
    int reuse = 0;
    for (size_t i = 0; i < g_slot_count; i++) {
        if (g_slots[i] && g_slots[i]->kernel == NULL) {
            index = i;
            reuse = 1;
            break;
        }
    }
    if (!reuse) {
        if (slot_table_reserve() != 0) {
            return -1;
        }
        index = g_slot_count;
    }
    mpy_kernel_slot_t *slot = reuse ? g_slots[index] : NULL;
    if (!slot) {
        slot = (mpy_kernel_slot_t *)calloc(1, sizeof(*slot));
        if (!slot) {
            return -1;
        }
        slot->index = (uint16_t)index;
    }
    if (!reuse) {
        g_slots[index] = slot;
        g_slot_count++;
    }
    slot->kernel = kernel;
    slot->generation = (slot->generation + 1) & MCMPY_GEN_MASK;
    if (slot->generation == 0) {
        slot->generation = 1;
    }
    *slot_out = slot;
    *handle_out = (int)((slot->generation << MCMPY_SLOT_BITS) | (uint32_t)index);
    return 0;
}

static int kernel_alloc_slot(void) {
    for (int attempt = 0; attempt < 2; attempt++) {
        mcmpy_kernel_t *k = mcmpy_kernel_create();
        if (k != NULL) {
            mpy_kernel_slot_t *slot = NULL;
            int handle = -1;
            if (slot_alloc(k, &slot, &handle) == 0) {
                g_kernel = k;
                g_active_slot = slot;
                return handle;
            }
            mcmpy_kernel_destroy(k);
        }
        if (attempt == 0) {
            gc_collect();
        }
    }
    mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("mcmpy kernel allocation failed"));
    return -1;
}

static int kernel_release_handle(int handle) {
    uint16_t index = 0;
    uint32_t generation = 0;
    if (handle_decode(handle, &index, &generation) != 0) {
        return -1;
    }
    mpy_kernel_slot_t *slot = g_slots[index];
    mcmpy_kernel_t *k = slot->kernel;
    if (g_radio_loop.ops) {
        (void)mcmpy_radio_loop_remove_kernel(&g_radio_loop, k);
    }
    mcmpy_kernel_set_tx_cb(k, NULL, NULL);
    mcmpy_kernel_set_gate_cb(k, NULL, NULL);
    mcmpy_kernel_set_forward_gate_cb(k, NULL, NULL);
    cb_table_clear(slot->index);
    mcmpy_kernel_destroy(k);
    slot->kernel = NULL;
    if (g_active_slot == slot) {
        g_kernel = NULL;
        g_active_slot = NULL;
    }
    return 0;
}

static void kernel_select_impl(int handle) {
    uint16_t index = 0;
    uint32_t generation = 0;
    if (handle_decode(handle, &index, &generation) != 0) {
        mp_raise_msg(&mp_type_ValueError, MP_ERROR_TEXT("invalid mcmpy kernel handle"));
    }
    mpy_kernel_slot_t *slot = g_slots[index];
    g_kernel = slot->kernel;
    g_active_slot = slot;
}

static mp_obj_t kernel_init_seed_common(const uint8_t *seed, const uint8_t *pubkey, const char *name,
                                        uint32_t freq_khz, uint32_t bw_hz, uint8_t sf, uint8_t cr) {
    mcmpy_kernel_t *prev_kernel = g_kernel;
    mpy_kernel_slot_t *prev_slot = g_active_slot;
    int handle = kernel_alloc_slot();
    mcmpy_kernel_t *k = g_kernel;
    if (seed) {
        mcmpy_kernel_set_identity_seed(k, seed, name);
    } else {
        mcmpy_kernel_set_identity(k, pubkey, name);
    }
    mcmpy_kernel_set_radio(k, freq_khz, bw_hz, sf, cr);
    mcmpy_kernel_set_tx_cb(k, NULL, NULL);
    mcmpy_kernel_set_gate_cb(k, NULL, NULL);
    mcmpy_kernel_set_forward_gate_cb(k, NULL, NULL);
    if (g_radio_ready) {
        int add_rc = mcmpy_radio_loop_add_kernel(&g_radio_loop, k);
        if (add_rc != 0) {
            gc_collect();
            add_rc = mcmpy_radio_loop_add_kernel(&g_radio_loop, k);
        }
        if (add_rc != 0) {
            (void)kernel_release_handle(handle);
            g_kernel = prev_kernel;
            g_active_slot = prev_slot;
            mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("mcmpy kernel allocation failed"));
        }
    }
    return mp_obj_new_int(handle);
}

static mp_obj_t mpy_init(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 6, 6, false);
    mp_obj_t pubkey_obj = args[0], name_obj = args[1], freq_obj = args[2];
    mp_obj_t bw_obj = args[3], sf_obj = args[4], cr_obj = args[5];
    const uint8_t *pub = NULL;
    size_t pub_len = 0;
    if (get_bytes(pubkey_obj, &pub, &pub_len) != 0 || pub_len != MCMPY_PUBKEY_SIZE) {
        mp_raise_ValueError(MP_ERROR_TEXT("pubkey must be 32 bytes"));
    }
    const char *name = mp_obj_str_get_str(name_obj);
    return kernel_init_seed_common(NULL, pub, name, (uint32_t)mp_obj_get_int(freq_obj),
                                   (uint32_t)mp_obj_get_int(bw_obj), (uint8_t)mp_obj_get_int(sf_obj),
                                   (uint8_t)mp_obj_get_int(cr_obj));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_init_obj, 6, 6, mpy_init);

static mp_obj_t mpy_init_seed(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 6, 6, false);
    mp_obj_t seed_obj = args[0], name_obj = args[1], freq_obj = args[2];
    mp_obj_t bw_obj = args[3], sf_obj = args[4], cr_obj = args[5];
    const uint8_t *seed = NULL;
    size_t seed_len = 0;
    if (get_bytes(seed_obj, &seed, &seed_len) != 0 || seed_len != 32) {
        mp_raise_ValueError(MP_ERROR_TEXT("seed must be 32 bytes"));
    }
    const char *name = mp_obj_str_get_str(name_obj);
    return kernel_init_seed_common(seed, NULL, name, (uint32_t)mp_obj_get_int(freq_obj),
                                   (uint32_t)mp_obj_get_int(bw_obj), (uint8_t)mp_obj_get_int(sf_obj),
                                   (uint8_t)mp_obj_get_int(cr_obj));
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_init_seed_obj, 6, 6, mpy_init_seed);

static mp_obj_t mpy_kernel_select(mp_obj_t handle_obj) {
    int handle = mp_obj_get_int(handle_obj);
    kernel_select_impl(handle);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_kernel_select_obj, mpy_kernel_select);

static mp_obj_t mpy_kernel_release(mp_obj_t handle_obj) {
    int handle = mp_obj_get_int(handle_obj);
    if (kernel_release_handle(handle) != 0) {
        mp_raise_msg(&mp_type_ValueError, MP_ERROR_TEXT("invalid mcmpy kernel handle"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_kernel_release_obj, mpy_kernel_release);

static int active_slot_index(void) {
    return g_active_slot ? (int)g_active_slot->index : -1;
}

static mp_obj_t mpy_set_tx_callback(mp_obj_t cb_obj) {
    require_kernel();
    int slot_index = active_slot_index();
    if (cb_obj == mp_const_none || cb_obj == MP_OBJ_NULL) {
        cb_table_set(slot_index, CB_KIND_TX, MP_OBJ_NULL);
        mcmpy_kernel_set_tx_cb(g_kernel, NULL, NULL);
    } else {
        cb_table_set(slot_index, CB_KIND_TX, cb_obj);
        mcmpy_kernel_set_tx_cb(g_kernel, mpy_tx_cb, g_active_slot);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_tx_callback_obj, mpy_set_tx_callback);

static mp_obj_t mpy_set_gate(mp_obj_t cb_obj) {
    require_kernel();
    int slot_index = active_slot_index();
    if (cb_obj == mp_const_none || cb_obj == MP_OBJ_NULL) {
        cb_table_set(slot_index, CB_KIND_GATE, MP_OBJ_NULL);
        mcmpy_kernel_set_gate_cb(g_kernel, NULL, NULL);
    } else {
        cb_table_set(slot_index, CB_KIND_GATE, cb_obj);
        mcmpy_kernel_set_gate_cb(g_kernel, mpy_gate_cb, g_active_slot);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_gate_obj, mpy_set_gate);

static mp_obj_t mpy_set_forward_gate(mp_obj_t cb_obj) {
    require_kernel();
    int slot_index = active_slot_index();
    if (cb_obj == mp_const_none || cb_obj == MP_OBJ_NULL) {
        cb_table_set(slot_index, CB_KIND_FORWARD, MP_OBJ_NULL);
        mcmpy_kernel_set_forward_gate_cb(g_kernel, NULL, NULL);
    } else {
        cb_table_set(slot_index, CB_KIND_FORWARD, cb_obj);
        mcmpy_kernel_set_forward_gate_cb(g_kernel, mpy_forward_gate_cb, g_active_slot);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_forward_gate_obj, mpy_set_forward_gate);

static mp_obj_t mpy_set_forwarding(mp_obj_t enabled_obj) {
    require_kernel();
    mcmpy_kernel_set_forwarding(g_kernel, mp_obj_is_true(enabled_obj) ? 1 : 0);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_forwarding_obj, mpy_set_forwarding);

static mp_obj_t mpy_set_airtime_factor(mp_obj_t af_obj) {
    require_kernel();
    mcmpy_kernel_set_airtime_factor(g_kernel, (float)mp_obj_get_float(af_obj));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_airtime_factor_obj, mpy_set_airtime_factor);

static mp_obj_t mpy_set_flood_limits(mp_obj_t flood_max_obj, mp_obj_t unscoped_obj, mp_obj_t advert_obj) {
    require_kernel();
    mcmpy_kernel_set_flood_limits(g_kernel, (uint8_t)mp_obj_get_int(flood_max_obj),
                                  (uint8_t)mp_obj_get_int(unscoped_obj),
                                  (uint8_t)mp_obj_get_int(advert_obj));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_3(mpy_set_flood_limits_obj, mpy_set_flood_limits);

static mp_obj_t mpy_set_loop_detect(mp_obj_t mode_obj) {
    require_kernel();
    mcmpy_kernel_set_loop_detect(g_kernel, (uint8_t)mp_obj_get_int(mode_obj));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_loop_detect_obj, mpy_set_loop_detect);

static mp_obj_t mpy_set_cad_enabled(mp_obj_t enabled_obj) {
    require_kernel();
    mcmpy_kernel_set_cad_enabled(g_kernel, mp_obj_is_true(enabled_obj) ? 1 : 0);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_cad_enabled_obj, mpy_set_cad_enabled);

static mp_obj_t mpy_set_identity_seed(mp_obj_t seed_obj, mp_obj_t name_obj) {
    require_kernel();
    const uint8_t *seed = NULL;
    size_t seed_len = 0;
    if (get_bytes(seed_obj, &seed, &seed_len) != 0 || seed_len != 32) {
        mp_raise_ValueError(MP_ERROR_TEXT("seed must be 32 bytes"));
    }
    mcmpy_kernel_set_identity_seed(g_kernel, seed, mp_obj_str_get_str(name_obj));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_set_identity_seed_obj, mpy_set_identity_seed);

static mp_obj_t mpy_set_identity_private(mp_obj_t priv_obj, mp_obj_t name_obj) {
    require_kernel();
    const uint8_t *priv = NULL;
    size_t priv_len = 0;
    if (get_bytes(priv_obj, &priv, &priv_len) != 0 || priv_len != 64) {
        mp_raise_ValueError(MP_ERROR_TEXT("private key must be 64 bytes"));
    }
    if (mcmpy_kernel_set_identity_private(g_kernel, priv, mp_obj_str_get_str(name_obj)) != 0) {
        mp_raise_ValueError(MP_ERROR_TEXT("invalid private key"));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_set_identity_private_obj, mpy_set_identity_private);

static mp_obj_t mpy_export_private_key(void) {
    require_kernel();
    uint8_t out[64];
    if (mcmpy_kernel_export_private_key(g_kernel, out) != 0) {
        return mp_const_none;
    }
    return mp_obj_new_bytes(out, sizeof(out));
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_export_private_key_obj, mpy_export_private_key);

static mp_obj_t mpy_set_event_mask(mp_obj_t mask_obj, mp_obj_t tx_obj) {
    require_kernel();
    mcmpy_kernel_set_event_mask(g_kernel, (uint32_t)mp_obj_get_int(mask_obj) & 0xFFFFu,
                                mp_obj_is_true(tx_obj) ? 1 : 0);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_set_event_mask_obj, mpy_set_event_mask);

static mp_obj_t mpy_inject_rx(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 4, 4, false);
    mp_obj_t frame_obj = args[0], snr_obj = args[1], rssi_obj = args[2], now_obj = args[3];
    require_kernel();
    const uint8_t *frame = NULL;
    size_t len = 0;
    if (get_bytes(frame_obj, &frame, &len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("frame must be bytes-like"));
    }
    int status = mcmpy_kernel_rx_frame(g_kernel, (uint32_t)mp_obj_get_int(now_obj), frame, len,
                                       (int16_t)mp_obj_get_int(snr_obj), (int16_t)mp_obj_get_int(rssi_obj));
    return mp_obj_new_int(status);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_inject_rx_obj, 4, 4, mpy_inject_rx);

static mp_obj_t mpy_tick(mp_obj_t now_obj) {
    require_kernel();
    uint32_t now = (uint32_t)mp_obj_get_int(now_obj);
    mcmpy_kernel_tick(g_kernel, now);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_tick_obj, mpy_tick);

static mp_obj_t mpy_radio_poll(mp_obj_t now_obj) {
    if (g_radio_ready) {
        mcmpy_radio_loop_poll(&g_radio_loop, (uint32_t)mp_obj_get_int(now_obj));
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_radio_poll_obj, mpy_radio_poll);

static mp_obj_t mpy_next_due_ms(mp_obj_t now_obj) {
    require_kernel();
    uint32_t delay = mcmpy_kernel_next_due_delay_ms(
        g_kernel, (uint32_t)mp_obj_get_int(now_obj));
    if (delay == 0xFFFFFFFFu) {
        return mp_obj_new_int(-1);
    }
    return mp_obj_new_int_from_uint(delay);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_next_due_ms_obj, mpy_next_due_ms);

static mp_obj_t mpy_usb_console_connected(void) {
#if defined(MCMPY_ESP32) && MICROPY_HW_ESP_USB_SERIAL_JTAG
    return mp_obj_new_bool(usb_serial_jtag_is_connected());
#elif defined(MCMPY_ESP32) && MICROPY_HW_USB_CDC
    return mp_obj_new_bool(tud_mounted());
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_usb_console_connected_obj, mpy_usb_console_connected);

#if defined(MCMPY_ESP32)
static esp_pm_lock_handle_t g_no_sleep_lock = NULL;
static int g_no_sleep_held = 0;
#endif

static mp_obj_t mpy_pm_configure(mp_obj_t max_obj, mp_obj_t min_obj, mp_obj_t light_obj) {
#if defined(MCMPY_ESP32)
    int max_mhz = mp_obj_get_int(max_obj);
    int min_mhz = mp_obj_get_int(min_obj);
    esp_pm_config_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    cfg.max_freq_mhz = max_mhz;
    cfg.min_freq_mhz = min_mhz;
    cfg.light_sleep_enable = mp_obj_is_true(light_obj);
    esp_err_t err = esp_pm_configure(&cfg);
    if (err == ESP_OK) {
        /* Let the clock switch settle before returning to Python. */
        int guard = 100;
        while (esp_rom_get_cpu_ticks_per_us() != max_mhz && guard-- > 0) {
            vTaskDelay(1);
        }
    }
    return mp_obj_new_int((int)err);
#else
    (void)max_obj;
    (void)min_obj;
    (void)light_obj;
    return mp_obj_new_int(-1);
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_3(mpy_pm_configure_obj, mpy_pm_configure);

static mp_obj_t mpy_pm_no_sleep(mp_obj_t enable_obj) {
#if defined(MCMPY_ESP32)
    int want = mp_obj_is_true(enable_obj) ? 1 : 0;
    if (g_no_sleep_lock == NULL) {
        esp_err_t err = esp_pm_lock_create(ESP_PM_NO_LIGHT_SLEEP, 0, "mcmpy", &g_no_sleep_lock);
        if (err != ESP_OK) {
            return mp_obj_new_int((int)err);
        }
    }
    esp_err_t err = ESP_OK;
    if (want && !g_no_sleep_held) {
        err = esp_pm_lock_acquire(g_no_sleep_lock);
        if (err == ESP_OK) {
            g_no_sleep_held = 1;
        }
    } else if (!want && g_no_sleep_held) {
        err = esp_pm_lock_release(g_no_sleep_lock);
        if (err == ESP_OK) {
            g_no_sleep_held = 0;
        }
    }
    return mp_obj_new_int((int)err);
#else
    (void)enable_obj;
    return mp_obj_new_int(0);
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_pm_no_sleep_obj, mpy_pm_no_sleep);

static mp_obj_t mpy_wait_ms(mp_obj_t ms_obj) {
#if defined(MCMPY_ESP32)
    uint32_t ms = (uint32_t)mp_obj_get_int(ms_obj);
    mp_handle_pending(MP_HANDLE_PENDING_CALLBACKS_AND_EXCEPTIONS);
    if (ms == 0) {
        return mp_const_false;
    }
    TickType_t ticks = pdMS_TO_TICKS(ms);
    if (ticks == 0) {
        ticks = 1;
    }
    MP_THREAD_GIL_EXIT();
    BaseType_t notified = ulTaskNotifyTake(pdTRUE, ticks);
    MP_THREAD_GIL_ENTER();
    mp_handle_pending(MP_HANDLE_PENDING_CALLBACKS_AND_EXCEPTIONS);
    return mp_obj_new_bool(notified > 0);
#else
    (void)ms_obj;
    return mp_const_none;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_wait_ms_obj, mpy_wait_ms);

static mp_obj_t mpy_wake_main(void) {
#if defined(MCMPY_ESP32)
    mp_hal_wake_main_task();
    return mp_const_true;
#else
    return mp_const_false;
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_wake_main_obj, mpy_wake_main);

static mp_obj_t mpy_bt_sleep(mp_obj_t enable_obj) {
#if defined(MCMPY_ESP32) && defined(CONFIG_BT_ENABLED)
    esp_err_t err = mp_obj_is_true(enable_obj) ? esp_bt_sleep_enable() : esp_bt_sleep_disable();
    return mp_obj_new_int((int)err);
#else
    (void)enable_obj;
    return mp_obj_new_int(-1);
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_bt_sleep_obj, mpy_bt_sleep);

static mp_obj_t mpy_ble_set_conn_params(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 4, 4, false);
#if defined(MCMPY_ESP32) && defined(CONFIG_BT_NIMBLE_ENABLED)
    uint16_t conn_handle = (uint16_t)mp_obj_get_int(args[0]);
    int conn_ms = mp_obj_get_int(args[1]);
    int latency = mp_obj_get_int(args[2]);
    int timeout_ms = mp_obj_get_int(args[3]);
    if (conn_ms < 7 || conn_ms > 4000) {
        return mp_obj_new_int(-2);
    }
    uint16_t interval = (uint16_t)((conn_ms * 1000 + 625) / 1250);
    if (interval < 6) {
        interval = 6;
    }
    uint16_t max_interval = interval + 12u; /* +15 ms: iOS accessory rule */
    if (max_interval > 3200u) {
        max_interval = 3200u;
    }
    if (latency < 0) {
        latency = 0;
    }
    if (latency > 499) {
        latency = 499;
    }
    uint16_t timeout = (uint16_t)((timeout_ms + 9) / 10);
    if (timeout < 10) {
        timeout = 10;
    }
    if (timeout > 3200) {
        timeout = 3200;
    }
    struct ble_gap_upd_params params;
    memset(&params, 0, sizeof(params));
    params.itvl_min = interval;
    params.itvl_max = max_interval;
    params.latency = (uint16_t)latency;
    params.supervision_timeout = timeout;
    params.min_ce_len = 0;
    params.max_ce_len = 0;
    int rc = ble_gap_update_params(conn_handle, &params);
    return mp_obj_new_int(rc);
#else
    (void)args;
    return mp_obj_new_int(-1);
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_ble_set_conn_params_obj, 4, 4, mpy_ble_set_conn_params);

static mp_obj_t mpy_ble_set_tx_power(mp_obj_t dbm_obj) {
#if defined(MCMPY_ESP32) && defined(CONFIG_BT_ENABLED)
    static const int8_t levels[] = {-12, -9, -6, -3, 0, 3, 6, 9};
    int dbm = mp_obj_get_int(dbm_obj);
    int best = 0;
    int best_diff = 1000;
    for (int i = 0; i < 8; i++) {
        int diff = levels[i] > dbm ? levels[i] - dbm : dbm - levels[i];
        if (diff < best_diff) {
            best_diff = diff;
            best = i;
        }
    }
    esp_power_level_t level = (esp_power_level_t)best;
    esp_err_t a = esp_ble_tx_power_set(ESP_BLE_PWR_TYPE_DEFAULT, level);
    esp_err_t b = esp_ble_tx_power_set(ESP_BLE_PWR_TYPE_ADV, level);
    return mp_obj_new_int((int)(a != ESP_OK ? a : b));
#else
    (void)dbm_obj;
    return mp_obj_new_int(-1);
#endif
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_ble_set_tx_power_obj, mpy_ble_set_tx_power);

static mp_obj_t mpy_pop_event(void) {
    require_kernel();
    mcmpy_event_t ev;
    if (!mcmpy_kernel_pop_event(g_kernel, &ev)) {
        return mp_const_none;
    }
    mp_obj_t items[9];
    items[0] = mp_obj_new_int(ev.type);
    items[1] = mp_obj_new_int(ev.flags);
    items[2] = mp_obj_new_int(ev.route);
    items[3] = mp_obj_new_int(ev.payload_type);
    items[4] = mp_obj_new_int(ev.snr_q4);
    items[5] = mp_obj_new_int(ev.rssi);
    items[6] = mp_obj_new_int_from_uint(ev.timestamp_ms);
    items[7] = mp_obj_new_int_from_uint(ev.detail);
    items[8] = mp_obj_new_bytes(ev.raw, ev.raw_len);
    return mp_obj_new_tuple(9, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_pop_event_obj, mpy_pop_event);

static mp_obj_t mpy_send_raw(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 4, 4, false);
    mp_obj_t frame_obj = args[0], now_obj = args[1], delay_obj = args[2], prio_obj = args[3];
    require_kernel();
    const uint8_t *frame = NULL;
    size_t len = 0;
    if (get_bytes(frame_obj, &frame, &len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("frame must be bytes-like"));
    }
    int rc = mcmpy_kernel_send_raw(g_kernel, (uint32_t)mp_obj_get_int(now_obj), frame, len,
                                   (uint32_t)mp_obj_get_int(delay_obj), (uint8_t)mp_obj_get_int(prio_obj));
    return mp_obj_new_int(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_send_raw_obj, 4, 4, mpy_send_raw);

static mp_obj_t mpy_send_packet(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 7, 7, false);
    mp_obj_t route_obj = args[0], type_obj = args[1], payload_obj = args[2], path_obj = args[3];
    mp_obj_t hash_size_obj = args[4], now_obj = args[5], delay_obj = args[6];
    require_kernel();
    const uint8_t *payload = NULL;
    size_t payload_len = 0;
    const uint8_t *path = NULL;
    size_t path_len = 0;
    if (get_bytes(payload_obj, &payload, &payload_len) != 0 || get_bytes(path_obj, &path, &path_len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("payload and path must be bytes-like"));
    }
    int rc = mcmpy_kernel_send_packet(g_kernel, (uint32_t)mp_obj_get_int(now_obj),
                                      (uint8_t)mp_obj_get_int(route_obj), (uint8_t)mp_obj_get_int(type_obj),
                                      payload, payload_len, path, path_len,
                                      (uint8_t)mp_obj_get_int(hash_size_obj), (uint32_t)mp_obj_get_int(delay_obj));
    return mp_obj_new_int(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_send_packet_obj, 7, 7, mpy_send_packet);

static mp_obj_t mpy_timer_add(mp_obj_t now_obj, mp_obj_t delay_obj, mp_obj_t period_obj) {
    require_kernel();
    uint32_t id = mcmpy_kernel_timer_add(g_kernel, (uint32_t)mp_obj_get_int(now_obj),
                                         (uint32_t)mp_obj_get_int(delay_obj), (uint32_t)mp_obj_get_int(period_obj));
    return mp_obj_new_int_from_uint(id);
}
static MP_DEFINE_CONST_FUN_OBJ_3(mpy_timer_add_obj, mpy_timer_add);

static mp_obj_t mpy_timer_cancel(mp_obj_t id_obj) {
    require_kernel();
    mcmpy_kernel_timer_cancel(g_kernel, (uint32_t)mp_obj_get_int(id_obj));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_timer_cancel_obj, mpy_timer_cancel);

static mp_obj_t contact_to_tuple(const mcmpy_contact_t *c) {
    mp_obj_t items[12];
    items[0] = mp_obj_new_bytes(c->pubkey, MCMPY_PUBKEY_SIZE);
    items[1] = mp_obj_new_str(c->name, strlen(c->name));
    items[2] = mp_obj_new_int(c->type);
    items[3] = mp_obj_new_int(c->flags);
    items[4] = mp_obj_new_int_from_uint(c->last_seen);
    items[5] = mp_obj_new_bytes(c->out_path, MCMPY_MAX_PATH);
    items[6] = mp_obj_new_int(c->out_path_len);
    items[7] = mp_obj_new_int(c->lat);
    items[8] = mp_obj_new_int(c->lon);
    items[9] = mp_obj_new_int_from_uint(c->last_advert);
    items[10] = mp_obj_new_int_from_uint(c->sync_since);
    items[11] = mp_obj_new_int_from_uint(c->lastmod);
    return mp_obj_new_tuple(12, items);
}

static mp_obj_t mpy_contact_add(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 5, 5, false);
    mp_obj_t pub_obj = args[0], name_obj = args[1], type_obj = args[2], flags_obj = args[3], now_obj = args[4];
    require_kernel();
    const uint8_t *pub = NULL;
    size_t pub_len = 0;
    if (get_bytes(pub_obj, &pub, &pub_len) != 0 || pub_len != MCMPY_PUBKEY_SIZE) {
        mp_raise_ValueError(MP_ERROR_TEXT("pubkey must be 32 bytes"));
    }
    int rc = mcmpy_kernel_contact_add(g_kernel, pub, mp_obj_str_get_str(name_obj), (uint8_t)mp_obj_get_int(type_obj),
                                      (uint8_t)mp_obj_get_int(flags_obj), (uint32_t)mp_obj_get_int(now_obj));
    return mp_obj_new_int(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_contact_add_obj, 5, 5, mpy_contact_add);

static mp_obj_t mpy_contacts(void) {
    require_kernel();
    int n = mcmpy_kernel_contact_count(g_kernel);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (int i = 0; i < n; i++) {
        mcmpy_contact_t c;
        if (mcmpy_kernel_contact_get(g_kernel, i, &c) == 0) {
            mp_obj_list_append(list, contact_to_tuple(&c));
        }
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_contacts_obj, mpy_contacts);

static mp_obj_t mpy_contact_find(mp_obj_t prefix_obj) {
    require_kernel();
    const uint8_t *prefix = NULL;
    size_t prefix_len = 0;
    if (get_bytes(prefix_obj, &prefix, &prefix_len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("prefix must be bytes-like"));
    }
    mcmpy_contact_t c;
    if (mcmpy_kernel_contact_find_prefix(g_kernel, prefix, prefix_len, &c) != 0) {
        return mp_const_none;
    }
    return contact_to_tuple(&c);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_contact_find_obj, mpy_contact_find);

static mp_obj_t mpy_contact_remove(mp_obj_t prefix_obj) {
    require_kernel();
    const uint8_t *prefix = NULL;
    size_t prefix_len = 0;
    if (get_bytes(prefix_obj, &prefix, &prefix_len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("prefix must be bytes-like"));
    }
    return mp_obj_new_bool(mcmpy_kernel_contact_remove(g_kernel, prefix, prefix_len) == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_contact_remove_obj, mpy_contact_remove);

static mp_obj_t mpy_contact_set_meta(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 6, 6, false);
    require_kernel();
    const uint8_t *pub = NULL, *path = NULL;
    size_t pub_len = 0, path_len = 0;
    if (get_bytes(args[0], &pub, &pub_len) != 0 || pub_len != MCMPY_PUBKEY_SIZE) {
        mp_raise_ValueError(MP_ERROR_TEXT("pubkey must be 32 bytes"));
    }
    if (get_bytes(args[1], &path, &path_len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("out_path must be bytes-like"));
    }
    int rc = mcmpy_kernel_contact_set_meta(g_kernel, pub, path, (uint8_t)mp_obj_get_int(args[2]),
                                           (int32_t)mp_obj_get_int(args[3]), (int32_t)mp_obj_get_int(args[4]),
                                           (uint32_t)mp_obj_get_int(args[5]));
    return mp_obj_new_bool(rc == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_contact_set_meta_obj, 6, 6, mpy_contact_set_meta);

static mp_obj_t mpy_contact_set_sync_since(mp_obj_t pub_obj, mp_obj_t sync_obj) {
    require_kernel();
    const uint8_t *pub = NULL;
    size_t pub_len = 0;
    if (get_bytes(pub_obj, &pub, &pub_len) != 0 || pub_len != MCMPY_PUBKEY_SIZE) {
        mp_raise_ValueError(MP_ERROR_TEXT("pubkey must be 32 bytes"));
    }
    int rc = mcmpy_kernel_contact_set_sync_since(g_kernel, pub, (uint32_t)mp_obj_get_int(sync_obj));
    return mp_obj_new_bool(rc == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_contact_set_sync_since_obj, mpy_contact_set_sync_since);

static mp_obj_t mpy_contact_set_lastmod(mp_obj_t pub_obj, mp_obj_t lastmod_obj) {
    require_kernel();
    const uint8_t *pub = NULL;
    size_t pub_len = 0;
    if (get_bytes(pub_obj, &pub, &pub_len) != 0 || pub_len != MCMPY_PUBKEY_SIZE) {
        mp_raise_ValueError(MP_ERROR_TEXT("pubkey must be 32 bytes"));
    }
    int rc = mcmpy_kernel_contact_set_lastmod(g_kernel, pub, (uint32_t)mp_obj_get_int(lastmod_obj));
    return mp_obj_new_bool(rc == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_contact_set_lastmod_obj, mpy_contact_set_lastmod);

static mp_obj_t mpy_channel_add(mp_obj_t name_obj, mp_obj_t hash_obj, mp_obj_t psk_obj) {
    require_kernel();
    const uint8_t *psk = NULL;
    size_t psk_len = 0;
    if (get_bytes(psk_obj, &psk, &psk_len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("psk must be bytes-like"));
    }
    int rc = mcmpy_kernel_channel_add(g_kernel, mp_obj_str_get_str(name_obj), (uint8_t)mp_obj_get_int(hash_obj), psk,
                                      psk_len);
    return mp_obj_new_int(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_3(mpy_channel_add_obj, mpy_channel_add);

static mp_obj_t mpy_channels(void) {
    require_kernel();
    int n = mcmpy_kernel_channel_count(g_kernel);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (int i = 0; i < n; i++) {
        mcmpy_channel_t ch;
        if (mcmpy_kernel_channel_get(g_kernel, i, &ch) == 0) {
            mp_obj_t items[2] = {mp_obj_new_str(ch.name, strlen(ch.name)), mp_obj_new_int(ch.hash)};
            mp_obj_list_append(list, mp_obj_new_tuple(2, items));
        }
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_channels_obj, mpy_channels);

static mp_obj_t mpy_channel_find(mp_obj_t name_obj) {
    require_kernel();
    mcmpy_channel_t ch;
    if (mcmpy_kernel_channel_find(g_kernel, mp_obj_str_get_str(name_obj), &ch) != 0) {
        return mp_const_none;
    }
    mp_obj_t items[2] = {mp_obj_new_str(ch.name, strlen(ch.name)), mp_obj_new_int(ch.hash)};
    return mp_obj_new_tuple(2, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_channel_find_obj, mpy_channel_find);

static mp_obj_t mpy_channel_remove(mp_obj_t name_obj) {
    require_kernel();
    return mp_obj_new_bool(mcmpy_kernel_channel_remove(g_kernel, mp_obj_str_get_str(name_obj)) == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_channel_remove_obj, mpy_channel_remove);

static mp_obj_t mpy_kv_set(mp_obj_t key_obj, mp_obj_t val_obj) {
    require_kernel();
    const uint8_t *val = NULL;
    size_t len = 0;
    if (get_bytes(val_obj, &val, &len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("value must be bytes-like"));
    }
    return mp_obj_new_bool(mcmpy_kernel_kv_set(g_kernel, mp_obj_str_get_str(key_obj), val, len) == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_kv_set_obj, mpy_kv_set);

static mp_obj_t mpy_kv_get(mp_obj_t key_obj) {
    require_kernel();
    uint8_t buf[MCMPY_KV_VALUE_SIZE];
    int len = mcmpy_kernel_kv_get(g_kernel, mp_obj_str_get_str(key_obj), buf, sizeof(buf));
    if (len < 0) {
        return mp_const_none;
    }
    return mp_obj_new_bytes(buf, (size_t)len);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_kv_get_obj, mpy_kv_get);

static mp_obj_t mpy_kv_del(mp_obj_t key_obj) {
    require_kernel();
    return mp_obj_new_bool(mcmpy_kernel_kv_del(g_kernel, mp_obj_str_get_str(key_obj)) == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_kv_del_obj, mpy_kv_del);

static mp_obj_t mpy_kv_list(void) {
    require_kernel();
    int n = mcmpy_kernel_kv_count(g_kernel);
    mp_obj_t list = mp_obj_new_list(0, NULL);
    for (int i = 0; i < n; i++) {
        char key[MCMPY_KV_KEY_SIZE];
        if (mcmpy_kernel_kv_key_at(g_kernel, i, key, sizeof(key)) == 0) {
            mp_obj_list_append(list, mp_obj_new_str(key, strlen(key)));
        }
    }
    return list;
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_kv_list_obj, mpy_kv_list);

static mp_obj_t mpy_stats(void) {
    require_kernel();
    mcmpy_stats_t st;
    mcmpy_kernel_stats(g_kernel, &st);
    mp_obj_t items[21] = {
        mp_obj_new_int_from_uint(st.rx_total),
        mp_obj_new_int_from_uint(st.rx_valid),
        mp_obj_new_int_from_uint(st.rx_dup),
        mp_obj_new_int_from_uint(st.rx_dropped_gate),
        mp_obj_new_int_from_uint(st.rx_forwarded),
        mp_obj_new_int_from_uint(st.rx_direct_forwarded),
        mp_obj_new_int_from_uint(st.rx_local),
        mp_obj_new_int_from_uint(st.tx_total),
        mp_obj_new_int_from_uint(st.tx_bytes),
        mp_obj_new_int_from_uint(st.tx_airtime_ms),
        mp_obj_new_int_from_uint(st.events_dropped),
        mp_obj_new_int_from_uint(st.timers_fired),
        mp_obj_new_int_from_uint(st.gate_calls),
        mp_obj_new_int_from_uint(st.gate_drops),
        mp_obj_new_int_from_uint(st.tx_queue_drops),
        mp_obj_new_int_from_uint(st.tx_flood),
        mp_obj_new_int_from_uint(st.tx_direct),
        mp_obj_new_int_from_uint(st.rx_flood),
        mp_obj_new_int_from_uint(st.rx_airtime_ms),
        mp_obj_new_int_from_uint(st.rx_errors),
        mp_obj_new_int_from_uint(st.tx_queue_len),
    };
    return mp_obj_new_tuple(21, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_stats_obj, mpy_stats);

static mp_obj_t mpy_reset_stats(void) {
    require_kernel();
    mcmpy_kernel_reset_stats(g_kernel);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_reset_stats_obj, mpy_reset_stats);

static mp_obj_t mpy_diag(void) {
    require_kernel();
    mcmpy_diag_t d;
    mcmpy_kernel_diag(g_kernel, &d);
    mp_obj_t items[25] = {
        mp_obj_new_int_from_uint(d.kernel_bytes),
        mp_obj_new_int_from_uint(d.table_bytes),
        mp_obj_new_int_from_uint(d.contact_count),
        mp_obj_new_int_from_uint(d.contact_cap),
        mp_obj_new_int_from_uint(d.contact_limit),
        mp_obj_new_int_from_uint(d.channel_count),
        mp_obj_new_int_from_uint(d.channel_cap),
        mp_obj_new_int_from_uint(d.channel_limit),
        mp_obj_new_int_from_uint(d.kv_count),
        mp_obj_new_int_from_uint(d.kv_cap),
        mp_obj_new_int_from_uint(d.kv_limit),
        mp_obj_new_int_from_uint(d.timer_active),
        mp_obj_new_int_from_uint(d.timer_slots),
        mp_obj_new_int_from_uint(d.timer_cap),
        mp_obj_new_int_from_uint(d.timer_limit),
        mp_obj_new_int_from_uint(d.event_count),
        mp_obj_new_int_from_uint(d.event_cap),
        mp_obj_new_int_from_uint(d.event_limit),
        mp_obj_new_int_from_uint(d.outbound_count),
        mp_obj_new_int_from_uint(d.outbound_cap),
        mp_obj_new_int_from_uint(d.outbound_limit),
        mp_obj_new_int_from_uint(d.dedup_count),
        mp_obj_new_int_from_uint(d.dedup_cap),
        mp_obj_new_int_from_uint(d.dedup_cursor),
        mp_obj_new_int_from_uint(d.dedup_limit),
    };
    return mp_obj_new_tuple(25, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_diag_obj, mpy_diag);


static mp_obj_t mpy_save_state(void) {
    require_kernel();
    int need = mcmpy_kernel_save(g_kernel, NULL, 0);
    if (need <= 0) {
        return mp_const_none;
    }
    uint8_t *buf = (uint8_t *)m_malloc((size_t)need);
    if (!buf) {
        mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("snapshot allocation failed"));
    }
    int rc = mcmpy_kernel_save(g_kernel, buf, (size_t)need);
    if (rc < 0) {
        m_del(uint8_t, buf, (size_t)need);
        return mp_const_none;
    }
    mp_obj_t out = mp_obj_new_bytes(buf, (size_t)rc);
    m_del(uint8_t, buf, (size_t)need);
    return out;
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_save_state_obj, mpy_save_state);

static mp_obj_t mpy_load_state(mp_obj_t data_obj) {
    require_kernel();
    const uint8_t *data = NULL;
    size_t len = 0;
    if (get_bytes(data_obj, &data, &len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("snapshot must be bytes-like"));
    }
    return mp_obj_new_bool(mcmpy_kernel_load(g_kernel, data, len) == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_load_state_obj, mpy_load_state);


/* Radio HAL: bridge the C SX1262 driver to MicroPython machine.SPI/Pin objects. */
static uint8_t radio_zero_buf[MCMPY_MAX_FRAME];

static int pin_set(mp_obj_t pin, int level) {
    if (pin == MP_OBJ_NULL) {
        return 0;
    }
    int ok = 0;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t dest[4];
        mp_load_method(pin, MP_QSTR_value, dest);
        dest[2] = mp_obj_new_int(level);
        mp_call_method_n_kw(1, 0, dest);
        nlr_pop();
        ok = 1;
    } else {
        g_hal_error = 1;
    }
    return ok;
}

static int pin_get(mp_obj_t pin) {
    if (pin == MP_OBJ_NULL) {
        return 0;
    }
    int value = 0;
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t dest[3];
        mp_load_method(pin, MP_QSTR_value, dest);
        mp_obj_t res = mp_call_method_n_kw(0, 0, dest);
        if (mp_obj_is_int(res)) {
            value = mp_obj_get_int(res) != 0;
        }
        nlr_pop();
    } else {
        g_hal_error = 1;
    }
    return value;
}

static void radio_hal_spi_xfer(void *ctx, const uint8_t *tx, uint8_t *rx, size_t len) {
    (void)ctx;
    if (g_hal_error) {
        return;
    }
    mp_obj_t spi = MP_STATE_VM(mpy_radio_spi);
    if (spi == MP_OBJ_NULL || len > sizeof(radio_zero_buf)) {
        g_hal_error = 1;
        return;
    }
#ifdef MCMPY_SPI_FASTPATH
    /* Native C fast path: call the machine.SPI protocol transfer directly
     * (no Python calls/bytearray allocations per SPI transaction). */
    if (mp_obj_is_obj(spi)) {
        mp_obj_type_t *type = (mp_obj_type_t *)mp_obj_get_type(spi);
        if (MP_OBJ_TYPE_HAS_SLOT(type, protocol)) {
            const mp_machine_spi_p_t *proto =
                (const mp_machine_spi_p_t *)MP_OBJ_TYPE_GET_SLOT(type, protocol);
            if (proto != NULL && proto->transfer != NULL) {
                nlr_buf_t fast_nlr;
                if (nlr_push(&fast_nlr) == 0) {
                    uint8_t *dest = rx ? rx : radio_zero_buf;
                    proto->transfer((mp_obj_base_t *)MP_OBJ_TO_PTR(spi), len, tx, dest);
                    nlr_pop();
                } else {
                    g_hal_error = 1;
                }
                return;
            }
        }
    }
#endif
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t tx_obj = mp_obj_new_bytes(tx, len);
        mp_obj_t dest[4];
        if (rx) {
            memset(radio_zero_buf, 0, len);
            mp_obj_t rx_obj = mp_obj_new_bytearray(len, radio_zero_buf);
            mp_load_method(spi, MP_QSTR_write_readinto, dest);
            dest[2] = tx_obj;
            dest[3] = rx_obj;
            mp_call_method_n_kw(2, 0, dest);
            mp_buffer_info_t bi;
            if (mp_get_buffer(rx_obj, &bi, MP_BUFFER_READ)) {
                memcpy(rx, bi.buf, len);
            } else {
                g_hal_error = 1;
            }
        } else {
            mp_load_method(spi, MP_QSTR_write, dest);
            dest[2] = tx_obj;
            mp_call_method_n_kw(1, 0, dest);
        }
        nlr_pop();
    } else {
        g_hal_error = 1;
    }
}

static void radio_hal_cs(void *ctx, int level) {
    (void)ctx;
    pin_set(MP_STATE_VM(mpy_radio_cs), level);
}

static void radio_hal_reset(void *ctx, int level) {
    (void)ctx;
    pin_set(MP_STATE_VM(mpy_radio_reset), level);
}

static int radio_hal_busy(void *ctx) {
    (void)ctx;
    return pin_get(MP_STATE_VM(mpy_radio_busy));
}

static uint32_t radio_hal_millis(void *ctx) {
    (void)ctx;
    return (uint32_t)mp_hal_ticks_ms();
}

static void radio_hal_delay_ms(void *ctx, uint32_t ms) {
    (void)ctx;
    mp_hal_delay_ms(ms);
}

static void radio_hal_antenna(void *ctx, int tx) {
    (void)ctx;
    mp_obj_t antenna = MP_STATE_VM(mpy_radio_antenna);
    if (antenna == MP_OBJ_NULL) {
        return;
    }
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_call_function_1(antenna, mp_obj_new_int(tx));
        nlr_pop();
    } else {
        g_hal_error = 1;
    }
}

static void radio_clear_refs(void) {
    MP_STATE_VM(mpy_radio_spi) = MP_OBJ_NULL;
    MP_STATE_VM(mpy_radio_cs) = MP_OBJ_NULL;
    MP_STATE_VM(mpy_radio_busy) = MP_OBJ_NULL;
    MP_STATE_VM(mpy_radio_reset) = MP_OBJ_NULL;
    MP_STATE_VM(mpy_radio_antenna) = MP_OBJ_NULL;
}

static void radio_shutdown_driver(void) {
    g_radio_ready = 0;
    g_radio_ops = NULL;
    g_radio_ctx = NULL;
}

static mp_obj_t mpy_radio_init(size_t n_pos_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum {
        ARG_spi,
        ARG_cs,
        ARG_busy,
        ARG_reset,
        ARG_antenna,
        ARG_freq_hz,
        ARG_bw_hz,
        ARG_sf,
        ARG_cr,
        ARG_preamble,
        ARG_tx_power,
        ARG_tcxo_mv,
        ARG_tcxo_start_us,
        ARG_sync_word,
        ARG_crc_on,
        ARG_invert_iq,
        ARG_rx_boost,
        ARG_dio2_rf_switch,
    };
    static const mp_arg_t allowed_args[] = {
        { MP_QSTR_spi, MP_ARG_REQUIRED | MP_ARG_OBJ, {.u_obj = MP_OBJ_NULL} },
        { MP_QSTR_cs, MP_ARG_REQUIRED | MP_ARG_OBJ, {.u_obj = MP_OBJ_NULL} },
        { MP_QSTR_busy, MP_ARG_OBJ, {.u_obj = MP_OBJ_NULL} },
        { MP_QSTR_reset, MP_ARG_OBJ, {.u_obj = MP_OBJ_NULL} },
        { MP_QSTR_antenna, MP_ARG_OBJ, {.u_obj = MP_OBJ_NULL} },
        { MP_QSTR_freq_hz, MP_ARG_INT, {.u_int = 869525000} },
        { MP_QSTR_bw_hz, MP_ARG_INT, {.u_int = 62500} },
        { MP_QSTR_sf, MP_ARG_INT, {.u_int = 8} },
        { MP_QSTR_cr, MP_ARG_INT, {.u_int = 5} },
        { MP_QSTR_preamble, MP_ARG_INT, {.u_int = 32} },
        { MP_QSTR_tx_power, MP_ARG_INT, {.u_int = 22} },
        { MP_QSTR_tcxo_mv, MP_ARG_INT, {.u_int = 0} },
        { MP_QSTR_tcxo_start_us, MP_ARG_INT, {.u_int = 5000} },
        { MP_QSTR_sync_word, MP_ARG_INT, {.u_int = 0x1424} },
        { MP_QSTR_crc_on, MP_ARG_INT, {.u_int = 1} },
        { MP_QSTR_invert_iq, MP_ARG_INT, {.u_int = 0} },
        { MP_QSTR_rx_boost, MP_ARG_INT, {.u_int = 1} },
        { MP_QSTR_dio2_rf_switch, MP_ARG_INT, {.u_int = 1} },
    };
    mp_arg_val_t args[MP_ARRAY_SIZE(allowed_args)];
    mp_arg_parse_all(n_pos_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed_args), allowed_args, args);

    if (g_radio_ready) {
        radio_shutdown_driver();
    }
    mcmpy_radio_loop_deinit(&g_radio_loop);
    radio_clear_refs();
    MP_STATE_VM(mpy_radio_spi) = args[ARG_spi].u_obj;
    MP_STATE_VM(mpy_radio_cs) = args[ARG_cs].u_obj;
    MP_STATE_VM(mpy_radio_busy) = args[ARG_busy].u_obj;
    MP_STATE_VM(mpy_radio_reset) = args[ARG_reset].u_obj;
    MP_STATE_VM(mpy_radio_antenna) = args[ARG_antenna].u_obj;

    mcmpy_radio_hal_t hal;
    memset(&hal, 0, sizeof(hal));
    hal.spi_xfer = radio_hal_spi_xfer;
    hal.cs = radio_hal_cs;
    hal.reset = radio_hal_reset;
    hal.busy = radio_hal_busy;
    hal.millis = radio_hal_millis;
    hal.delay_ms = radio_hal_delay_ms;
    hal.antenna = radio_hal_antenna;

    g_hal_error = 0;
    int rc;
    mcmpy_sx1262_config_t cfg;
    mcmpy_sx1262_default_config(&cfg);
    cfg.freq_hz = (uint32_t)args[ARG_freq_hz].u_int;
    cfg.bw_hz = (uint32_t)args[ARG_bw_hz].u_int;
    cfg.sf = (uint8_t)args[ARG_sf].u_int;
    cfg.cr = (uint8_t)args[ARG_cr].u_int;
    cfg.preamble_len = (uint16_t)args[ARG_preamble].u_int;
    cfg.tx_power_dbm = (int8_t)args[ARG_tx_power].u_int;
    cfg.tcxo_mv = (uint16_t)args[ARG_tcxo_mv].u_int;
    cfg.tcxo_start_us = (uint32_t)args[ARG_tcxo_start_us].u_int;
    cfg.sync_word = (uint16_t)args[ARG_sync_word].u_int;
    cfg.crc_on = args[ARG_crc_on].u_int ? 1 : 0;
    cfg.invert_iq = args[ARG_invert_iq].u_int ? 1 : 0;
    cfg.rx_boost = args[ARG_rx_boost].u_int ? 1 : 0;
    cfg.dio2_rf_switch = args[ARG_dio2_rf_switch].u_int ? 1 : 0;
    rc = mcmpy_sx1262_init(&g_sx_radio, &hal, &cfg);
    if (rc != MCMPY_RADIO_OK || g_hal_error) {
        radio_clear_refs();
        mp_raise_msg(&mp_type_OSError, MP_ERROR_TEXT("SX1262 init failed"));
    }
    g_radio_ops = &mcmpy_sx1262_radio_ops;
    g_radio_ctx = &g_sx_radio;
    mcmpy_kernel_t *first = NULL;
    for (size_t i = 0; i < g_slot_count; i++) {
        if (g_slots[i] && g_slots[i]->kernel) {
            first = g_slots[i]->kernel;
            break;
        }
    }
    rc = mcmpy_radio_loop_init(&g_radio_loop, g_radio_ops, g_radio_ctx, first);
    if (rc != MCMPY_RADIO_OK && !g_hal_error) {
        gc_collect();
        rc = mcmpy_radio_loop_init(&g_radio_loop, g_radio_ops, g_radio_ctx, first);
    }
    if (rc != MCMPY_RADIO_OK || g_hal_error) {
        radio_shutdown_driver();
        radio_clear_refs();
        mp_raise_msg(&mp_type_OSError, MP_ERROR_TEXT("radio loop init failed"));
    }
    for (size_t i = 0; i < g_slot_count; i++) {
        if (g_slots[i] && g_slots[i]->kernel && g_slots[i]->kernel != first) {
            int add_rc = mcmpy_radio_loop_add_kernel(&g_radio_loop, g_slots[i]->kernel);
            if (add_rc != 0) {
                gc_collect();
                add_rc = mcmpy_radio_loop_add_kernel(&g_radio_loop, g_slots[i]->kernel);
            }
            if (add_rc != 0) {
                mcmpy_radio_loop_deinit(&g_radio_loop);
                radio_shutdown_driver();
                radio_clear_refs();
                mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("mcmpy radio loop allocation failed"));
            }
        }
    }
    g_radio_ready = 1;
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(mpy_radio_init_obj, 2, mpy_radio_init);

static mp_obj_t mpy_radio_deinit(void) {
    if (g_radio_ready) {
        if (g_radio_ops && g_radio_ctx) {
            g_radio_ops->sleep(g_radio_ctx, 1);
        }
        radio_shutdown_driver();
    } else {
        g_radio_ops = NULL;
        g_radio_ctx = NULL;
    }
    mcmpy_radio_loop_deinit(&g_radio_loop);
    for (size_t i = 0; i < g_slot_count; i++) {
        if (g_slots[i] && g_slots[i]->kernel) {
            mcmpy_kernel_set_tx_cb(g_slots[i]->kernel, NULL, NULL);
        }
    }
    radio_clear_refs();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_radio_deinit_obj, mpy_radio_deinit);

static mp_obj_t mpy_radio_status(void) {
    if (!g_radio_ready || !g_radio_ops || !g_radio_ctx) {
        mp_obj_t items[16] = {mp_obj_new_int(0), mp_obj_new_int(0), mp_obj_new_int(0),
                              mp_obj_new_int_from_uint(0), mp_obj_new_int_from_uint(0), mp_obj_new_int(0),
                              mp_obj_new_int(0), mp_obj_new_int_from_uint(0), mp_obj_new_int(0),
                              mp_obj_new_int(0), mp_obj_new_int(MCMPY_RADIO_LOOP_TX_QUEUE_MAX),
                              mp_obj_new_int(0), mp_obj_new_int(0), mp_obj_new_int(0),
                              mp_obj_new_int(0), mp_obj_new_int(0)};
        return mp_obj_new_tuple(16, items);
    }
    mp_obj_t items[16] = {
        mp_obj_new_int(1),
        mp_obj_new_int(g_radio_ops->rx_active(g_radio_ctx)),
        mp_obj_new_int(g_radio_ops->tx_busy(g_radio_ctx)),
        mp_obj_new_int_from_uint(g_radio_loop.rx_frames),
        mp_obj_new_int_from_uint(g_radio_loop.tx_dropped),
        mp_obj_new_int(g_radio_ops->last_irq(g_radio_ctx)),
        mp_obj_new_int(mcmpy_radio_loop_noise_floor(&g_radio_loop)),
        mp_obj_new_int_from_uint(mcmpy_radio_loop_cad_busy_count(&g_radio_loop)),
        mp_obj_new_int(g_radio_loop.tx_count),
        mp_obj_new_int(g_radio_loop.tx_cap),
        mp_obj_new_int(MCMPY_RADIO_LOOP_TX_QUEUE_MAX),
        mp_obj_new_int(g_radio_loop.kernel_count),
        mp_obj_new_int(g_radio_loop.kernel_cap),
        mp_obj_new_int(g_radio_loop.tx_in_flight),
        mp_obj_new_int(g_radio_loop.last_rx_snr_q4),
        mp_obj_new_int(g_radio_loop.last_rx_rssi),
    };
    return mp_obj_new_tuple(16, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_radio_status_obj, mpy_radio_status);

static mp_obj_t mpy_radio_set_frequency(mp_obj_t freq_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    g_hal_error = 0;
    return mp_obj_new_int(g_radio_ops->set_frequency(g_radio_ctx, (uint32_t)mp_obj_get_int(freq_obj)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_radio_set_frequency_obj, mpy_radio_set_frequency);

static mp_obj_t mpy_radio_set_modem(mp_obj_t bw_obj, mp_obj_t sf_obj, mp_obj_t cr_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    g_hal_error = 0;
    return mp_obj_new_int(g_radio_ops->set_modem(g_radio_ctx, (uint32_t)mp_obj_get_int(bw_obj),
                                                 (uint8_t)mp_obj_get_int(sf_obj),
                                                 (uint8_t)mp_obj_get_int(cr_obj)));
}
static MP_DEFINE_CONST_FUN_OBJ_3(mpy_radio_set_modem_obj, mpy_radio_set_modem);

static mp_obj_t mpy_radio_set_preamble(mp_obj_t preamble_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    g_hal_error = 0;
    return mp_obj_new_int(g_radio_ops->set_preamble(g_radio_ctx, (uint16_t)mp_obj_get_int(preamble_obj)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_radio_set_preamble_obj, mpy_radio_set_preamble);

static mp_obj_t mpy_radio_set_tx_power(mp_obj_t dbm_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    g_hal_error = 0;
    return mp_obj_new_int(g_radio_ops->set_tx_power(g_radio_ctx, (int8_t)mp_obj_get_int(dbm_obj)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_radio_set_tx_power_obj, mpy_radio_set_tx_power);

static mp_obj_t mpy_radio_set_rx_duty_cycle(mp_obj_t rx_obj, mp_obj_t sleep_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    g_hal_error = 0;
    int rc = g_radio_ops->set_rx_duty_cycle(g_radio_ctx, (uint32_t)mp_obj_get_int(rx_obj),
                                            (uint32_t)mp_obj_get_int(sleep_obj));
    return mp_obj_new_int(rc);
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_radio_set_rx_duty_cycle_obj, mpy_radio_set_rx_duty_cycle);

static mp_obj_t mpy_radio_set_int_thresh(mp_obj_t db_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    return mp_obj_new_int(mcmpy_radio_loop_set_int_thresh(&g_radio_loop, mp_obj_get_int(db_obj)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_radio_set_int_thresh_obj, mpy_radio_set_int_thresh);

static mp_obj_t mpy_radio_set_agc_reset_interval(mp_obj_t seconds_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    return mp_obj_new_int(
        mcmpy_radio_loop_set_agc_reset_interval(&g_radio_loop, mp_obj_get_int(seconds_obj)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_radio_set_agc_reset_interval_obj, mpy_radio_set_agc_reset_interval);

static mp_obj_t mpy_radio_sleep(mp_obj_t warm_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    g_hal_error = 0;
    return mp_obj_new_int(g_radio_ops->sleep(g_radio_ctx, mp_obj_is_true(warm_obj)));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_radio_sleep_obj, mpy_radio_sleep);

static mp_obj_t mpy_radio_standby(void) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    g_hal_error = 0;
    return mp_obj_new_int(g_radio_ops->standby(g_radio_ctx));
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_radio_standby_obj, mpy_radio_standby);

static mp_obj_t mpy_radio_set_rx_boost(mp_obj_t boost_obj) {
    if (!g_radio_ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("radio not initialized"));
    }
    g_hal_error = 0;
    return mp_obj_new_int(mcmpy_sx1262_set_rx_boost(&g_sx_radio, mp_obj_is_true(boost_obj) ? 1 : 0));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_radio_set_rx_boost_obj, mpy_radio_set_rx_boost);


static mp_obj_t mpy_set_name(mp_obj_t name_obj) {
    require_kernel();
    mcmpy_kernel_set_name(g_kernel, mp_obj_str_get_str(name_obj));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_name_obj, mpy_set_name);

static mp_obj_t mpy_get_name(void) {
    require_kernel();
    const char *name = mcmpy_kernel_get_name(g_kernel);
    if (!name) name = "";
    return mp_obj_new_str(name, strlen(name));
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_get_name_obj, mpy_get_name);

static mp_obj_t mpy_set_radio(size_t n_args, const mp_obj_t *args) {
    mp_arg_check_num(n_args, 0, 4, 4, false);
    require_kernel();
    mcmpy_kernel_set_radio(g_kernel, (uint32_t)mp_obj_get_int(args[0]), (uint32_t)mp_obj_get_int(args[1]),
                           (uint8_t)mp_obj_get_int(args[2]), (uint8_t)mp_obj_get_int(args[3]));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_set_radio_obj, 4, 4, mpy_set_radio);

static mp_obj_t mpy_set_preamble(mp_obj_t preamble_obj) {
    require_kernel();
    mcmpy_kernel_set_preamble(g_kernel, (uint16_t)mp_obj_get_int(preamble_obj));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_preamble_obj, mpy_set_preamble);

static mp_obj_t mpy_channel_get_at(mp_obj_t idx_obj) {
    require_kernel();
    int idx = mp_obj_get_int(idx_obj);
    char name[MCMPY_NAME_SIZE];
    uint8_t hash = 0, psk[MCMPY_MAX_PSK];
    uint8_t psk_len = 0;
    if (mcmpy_kernel_channel_get_at(g_kernel, idx, name, sizeof(name), &hash, psk, sizeof(psk), &psk_len) != 0) {
        return mp_const_none;
    }
    mp_obj_t items[3] = {
        mp_obj_new_str(name, strlen(name)),
        mp_obj_new_int(hash),
        mp_obj_new_bytes(psk, psk_len),
    };
    return mp_obj_new_tuple(3, items);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_channel_get_at_obj, mpy_channel_get_at);

static mp_obj_t mpy_channel_set_at(mp_obj_t idx_obj, mp_obj_t name_obj, mp_obj_t psk_obj) {
    require_kernel();
    const uint8_t *psk = NULL;
    size_t psk_len = 0;
    if (get_bytes(psk_obj, &psk, &psk_len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("psk must be bytes-like"));
    }
    int rc = mcmpy_kernel_channel_set_at(g_kernel, mp_obj_get_int(idx_obj), mp_obj_str_get_str(name_obj), psk, psk_len);
    return mp_obj_new_bool(rc == 0);
}
static MP_DEFINE_CONST_FUN_OBJ_3(mpy_channel_set_at_obj, mpy_channel_set_at);


static mp_obj_t mpy_pubkey(void) {
    require_kernel();
    uint8_t pub[MCMPY_PUBKEY_SIZE];
    mcmpy_kernel_get_pubkey(g_kernel, pub);
    return mp_obj_new_bytes(pub, sizeof(pub));
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_pubkey_obj, mpy_pubkey);

static mp_obj_t mpy_can_sign(void) {
    require_kernel();
    return mp_obj_new_bool(mcmpy_kernel_can_sign(g_kernel) == 1);
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_can_sign_obj, mpy_can_sign);

static mp_obj_t mpy_sign(mp_obj_t msg_obj) {
    require_kernel();
    const uint8_t *msg = NULL;
    size_t len = 0;
    if (get_bytes(msg_obj, &msg, &len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("message must be bytes-like"));
    }
    uint8_t sig[MCMPY_CRYPTO_SIG_SIZE];
    if (mcmpy_kernel_sign(g_kernel, msg, len, sig) != 0) {
        return mp_const_none;
    }
    return mp_obj_new_bytes(sig, sizeof(sig));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_sign_obj, mpy_sign);

static mp_obj_t mpy_shared_secret(mp_obj_t peer_obj) {
    require_kernel();
    const uint8_t *peer = NULL;
    size_t len = 0;
    if (get_bytes(peer_obj, &peer, &len) != 0 || len != MCMPY_PUBKEY_SIZE) {
        mp_raise_ValueError(MP_ERROR_TEXT("peer pubkey must be 32 bytes"));
    }
    uint8_t out[32];
    if (mcmpy_kernel_shared_secret(g_kernel, peer, out) != 0) {
        return mp_const_none;
    }
    return mp_obj_new_bytes(out, sizeof(out));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_shared_secret_obj, mpy_shared_secret);

static mp_obj_t mpy_crypto_codec(mp_obj_t secret_obj, mp_obj_t data_obj,
                                 int (*fn)(const uint8_t *, const uint8_t *, size_t, uint8_t *, size_t)) {
    const uint8_t *secret = NULL, *data = NULL;
    size_t secret_len = 0, len = 0;
    if (get_bytes(secret_obj, &secret, &secret_len) != 0 || secret_len != 32) {
        mp_raise_ValueError(MP_ERROR_TEXT("secret must be 32 bytes"));
    }
    if (get_bytes(data_obj, &data, &len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("data must be bytes-like"));
    }
    uint8_t out[512];
    int rc = fn(secret, data, len, out, sizeof(out));
    if (rc < 0) {
        return mp_const_none;
    }
    return mp_obj_new_bytes(out, (size_t)rc);
}

static mp_obj_t mpy_crypto_encrypt_then_mac(mp_obj_t secret_obj, mp_obj_t data_obj) {
    return mpy_crypto_codec(secret_obj, data_obj, mcmpy_crypto_encrypt_then_mac);
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_crypto_encrypt_then_mac_obj, mpy_crypto_encrypt_then_mac);

static mp_obj_t mpy_crypto_mac_then_decrypt(mp_obj_t secret_obj, mp_obj_t data_obj) {
    return mpy_crypto_codec(secret_obj, data_obj, mcmpy_crypto_mac_then_decrypt);
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_crypto_mac_then_decrypt_obj, mpy_crypto_mac_then_decrypt);

static mp_obj_t mpy_crypto_hmac_sha256(mp_obj_t key_obj, mp_obj_t data_obj) {
    const uint8_t *key = NULL, *data = NULL;
    size_t key_len = 0, len = 0;
    if (get_bytes(key_obj, &key, &key_len) != 0 || get_bytes(data_obj, &data, &len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("key and data must be bytes-like"));
    }
    uint8_t out[32];
    mcmpy_crypto_hmac_sha256(key, key_len, data, len, out);
    return mp_obj_new_bytes(out, sizeof(out));
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_crypto_hmac_sha256_obj, mpy_crypto_hmac_sha256);

static mp_obj_t mpy_crypto_verify(mp_obj_t pub_obj, mp_obj_t msg_obj, mp_obj_t sig_obj) {
    const uint8_t *pub = NULL, *msg = NULL, *sig = NULL;
    size_t pub_len = 0, msg_len = 0, sig_len = 0;
    if (get_bytes(pub_obj, &pub, &pub_len) != 0 || get_bytes(msg_obj, &msg, &msg_len) != 0 ||
        get_bytes(sig_obj, &sig, &sig_len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("arguments must be bytes-like"));
    }
    if (pub_len != 32 || sig_len != 64) {
        return mp_obj_new_bool(false);
    }
    return mp_obj_new_bool(mcmpy_crypto_ed25519_verify(pub, msg, msg_len, sig) == 1);
}
static MP_DEFINE_CONST_FUN_OBJ_3(mpy_crypto_verify_obj, mpy_crypto_verify);

static mp_obj_t mpy_crypto_ed25519_public(mp_obj_t seed_obj) {
    const uint8_t *seed = NULL;
    size_t len = 0;
    if (get_bytes(seed_obj, &seed, &len) != 0 || len != 32) {
        mp_raise_ValueError(MP_ERROR_TEXT("seed must be 32 bytes"));
    }
    uint8_t pub[32], priv[64];
    mcmpy_crypto_ed25519_keypair(seed, pub, priv);
    return mp_obj_new_bytes(pub, sizeof(pub));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_crypto_ed25519_public_obj, mpy_crypto_ed25519_public);

static mp_obj_t mpy_crypto_ed25519_public_from_private(mp_obj_t priv_obj) {
    const uint8_t *priv = NULL;
    size_t priv_len = 0;
    if (get_bytes(priv_obj, &priv, &priv_len) != 0 || priv_len != 64) {
        mp_raise_ValueError(MP_ERROR_TEXT("private key must be 64 bytes"));
    }
    uint8_t pub[32];
    mcmpy_crypto_ed25519_public(priv, pub);
    return mp_obj_new_bytes(pub, sizeof(pub));
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_crypto_ed25519_public_from_private_obj,
                                  mpy_crypto_ed25519_public_from_private);

static mp_obj_t mpy_crypto_ed25519_shared_secret_from_private(mp_obj_t priv_obj, mp_obj_t peer_obj) {
    const uint8_t *priv = NULL, *peer = NULL;
    size_t priv_len = 0, peer_len = 0;
    if (get_bytes(priv_obj, &priv, &priv_len) != 0 || priv_len != 64) {
        mp_raise_ValueError(MP_ERROR_TEXT("private key must be 64 bytes"));
    }
    if (get_bytes(peer_obj, &peer, &peer_len) != 0 || peer_len != 32) {
        mp_raise_ValueError(MP_ERROR_TEXT("peer pubkey must be 32 bytes"));
    }
    uint8_t out[32];
    mcmpy_crypto_ed25519_shared_secret(priv, peer, out);
    return mp_obj_new_bytes(out, sizeof(out));
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_crypto_ed25519_shared_secret_from_private_obj,
                                  mpy_crypto_ed25519_shared_secret_from_private);

static mp_obj_t mpy_crypto_ed25519_sign(mp_obj_t seed_obj, mp_obj_t msg_obj) {
    const uint8_t *seed = NULL, *msg = NULL;
    size_t seed_len = 0, len = 0;
    if (get_bytes(seed_obj, &seed, &seed_len) != 0 || seed_len != 32) {
        mp_raise_ValueError(MP_ERROR_TEXT("seed must be 32 bytes"));
    }
    if (get_bytes(msg_obj, &msg, &len) != 0) {
        mp_raise_TypeError(MP_ERROR_TEXT("message must be bytes-like"));
    }
    uint8_t pub[32], priv[64], sig[64];
    mcmpy_crypto_ed25519_keypair(seed, pub, priv);
    mcmpy_crypto_ed25519_sign(priv, pub, msg, len, sig);
    return mp_obj_new_bytes(sig, sizeof(sig));
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_crypto_ed25519_sign_obj, mpy_crypto_ed25519_sign);

static mp_obj_t mpy_crypto_ed25519_shared_secret(mp_obj_t seed_obj, mp_obj_t peer_obj) {
    const uint8_t *seed = NULL, *peer = NULL;
    size_t seed_len = 0, peer_len = 0;
    if (get_bytes(seed_obj, &seed, &seed_len) != 0 || seed_len != 32) {
        mp_raise_ValueError(MP_ERROR_TEXT("seed must be 32 bytes"));
    }
    if (get_bytes(peer_obj, &peer, &peer_len) != 0 || peer_len != 32) {
        mp_raise_ValueError(MP_ERROR_TEXT("peer pubkey must be 32 bytes"));
    }
    uint8_t pub[32], priv[64], out[32];
    mcmpy_crypto_ed25519_keypair(seed, pub, priv);
    mcmpy_crypto_ed25519_shared_secret(priv, peer, out);
    return mp_obj_new_bytes(out, sizeof(out));
}
static MP_DEFINE_CONST_FUN_OBJ_2(mpy_crypto_ed25519_shared_secret_obj, mpy_crypto_ed25519_shared_secret);

extern const mp_obj_module_t mpy_mcmpy_module;

static mp_obj_t mpy_module_init(void) {
    mcmpy_radio_loop_deinit(&g_radio_loop);
    for (size_t i = 0; i < g_slot_count; i++) {
        if (g_slots[i]) {
            if (g_slots[i]->kernel) {
                mcmpy_kernel_destroy(g_slots[i]->kernel);
            }
            free(g_slots[i]);
        }
    }
    free(g_slots);
    g_slots = NULL;
    g_slot_count = 0;
    g_slot_cap = 0;
    g_kernel = NULL;
    g_active_slot = NULL;
    memset(&g_sx_radio, 0, sizeof(g_sx_radio));
    g_radio_ops = NULL;
    g_radio_ctx = NULL;
    g_radio_ready = 0;
    g_hal_error = 0;
    radio_clear_refs();
    MP_STATE_VM(mpy_cb_table) = MP_OBJ_NULL;
    /* Built-in modules are not cached by import automatically; cache this
     * module so __init__ runs once per VM, not on every `import _mcmpy`. */
    mp_obj_dict_store(MP_OBJ_FROM_PTR(&MP_STATE_VM(mp_loaded_modules_dict)),
                      MP_OBJ_NEW_QSTR(MP_QSTR__mcmpy),
                      MP_OBJ_FROM_PTR(&mpy_mcmpy_module));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_module_init_obj, mpy_module_init);

static const mp_rom_map_elem_t mpy_mcmpy_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__mcmpy) },
    { MP_ROM_QSTR(MP_QSTR___init__), MP_ROM_PTR(&mpy_module_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&mpy_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_init_seed), MP_ROM_PTR(&mpy_init_seed_obj) },
    { MP_ROM_QSTR(MP_QSTR_kernel_select), MP_ROM_PTR(&mpy_kernel_select_obj) },
    { MP_ROM_QSTR(MP_QSTR_kernel_release), MP_ROM_PTR(&mpy_kernel_release_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_tx_callback), MP_ROM_PTR(&mpy_set_tx_callback_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_gate), MP_ROM_PTR(&mpy_set_gate_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_forward_gate), MP_ROM_PTR(&mpy_set_forward_gate_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_forwarding), MP_ROM_PTR(&mpy_set_forwarding_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_airtime_factor), MP_ROM_PTR(&mpy_set_airtime_factor_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_flood_limits), MP_ROM_PTR(&mpy_set_flood_limits_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_loop_detect), MP_ROM_PTR(&mpy_set_loop_detect_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_cad_enabled), MP_ROM_PTR(&mpy_set_cad_enabled_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_identity_seed), MP_ROM_PTR(&mpy_set_identity_seed_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_identity_private), MP_ROM_PTR(&mpy_set_identity_private_obj) },
    { MP_ROM_QSTR(MP_QSTR_export_private_key), MP_ROM_PTR(&mpy_export_private_key_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_event_mask), MP_ROM_PTR(&mpy_set_event_mask_obj) },
    { MP_ROM_QSTR(MP_QSTR_inject_rx), MP_ROM_PTR(&mpy_inject_rx_obj) },
    { MP_ROM_QSTR(MP_QSTR_tick), MP_ROM_PTR(&mpy_tick_obj) },
    { MP_ROM_QSTR(MP_QSTR_next_due_ms), MP_ROM_PTR(&mpy_next_due_ms_obj) },
    { MP_ROM_QSTR(MP_QSTR_usb_console_connected), MP_ROM_PTR(&mpy_usb_console_connected_obj) },
    { MP_ROM_QSTR(MP_QSTR_pm_configure), MP_ROM_PTR(&mpy_pm_configure_obj) },
    { MP_ROM_QSTR(MP_QSTR_pm_no_sleep), MP_ROM_PTR(&mpy_pm_no_sleep_obj) },
    { MP_ROM_QSTR(MP_QSTR_wait_ms), MP_ROM_PTR(&mpy_wait_ms_obj) },
    { MP_ROM_QSTR(MP_QSTR_wake_main), MP_ROM_PTR(&mpy_wake_main_obj) },
    { MP_ROM_QSTR(MP_QSTR_bt_sleep), MP_ROM_PTR(&mpy_bt_sleep_obj) },
    { MP_ROM_QSTR(MP_QSTR_ble_set_conn_params), MP_ROM_PTR(&mpy_ble_set_conn_params_obj) },
    { MP_ROM_QSTR(MP_QSTR_ble_set_tx_power), MP_ROM_PTR(&mpy_ble_set_tx_power_obj) },
    { MP_ROM_QSTR(MP_QSTR_pop_event), MP_ROM_PTR(&mpy_pop_event_obj) },
    { MP_ROM_QSTR(MP_QSTR_send_raw), MP_ROM_PTR(&mpy_send_raw_obj) },
    { MP_ROM_QSTR(MP_QSTR_send_packet), MP_ROM_PTR(&mpy_send_packet_obj) },
    { MP_ROM_QSTR(MP_QSTR_timer_add), MP_ROM_PTR(&mpy_timer_add_obj) },
    { MP_ROM_QSTR(MP_QSTR_timer_cancel), MP_ROM_PTR(&mpy_timer_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_add), MP_ROM_PTR(&mpy_contact_add_obj) },
    { MP_ROM_QSTR(MP_QSTR_contacts), MP_ROM_PTR(&mpy_contacts_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_find), MP_ROM_PTR(&mpy_contact_find_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_remove), MP_ROM_PTR(&mpy_contact_remove_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_set_meta), MP_ROM_PTR(&mpy_contact_set_meta_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_set_sync_since), MP_ROM_PTR(&mpy_contact_set_sync_since_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_set_lastmod), MP_ROM_PTR(&mpy_contact_set_lastmod_obj) },
    { MP_ROM_QSTR(MP_QSTR_channel_add), MP_ROM_PTR(&mpy_channel_add_obj) },
    { MP_ROM_QSTR(MP_QSTR_channels), MP_ROM_PTR(&mpy_channels_obj) },
    { MP_ROM_QSTR(MP_QSTR_channel_find), MP_ROM_PTR(&mpy_channel_find_obj) },
    { MP_ROM_QSTR(MP_QSTR_channel_remove), MP_ROM_PTR(&mpy_channel_remove_obj) },
    { MP_ROM_QSTR(MP_QSTR_kv_set), MP_ROM_PTR(&mpy_kv_set_obj) },
    { MP_ROM_QSTR(MP_QSTR_kv_get), MP_ROM_PTR(&mpy_kv_get_obj) },
    { MP_ROM_QSTR(MP_QSTR_kv_del), MP_ROM_PTR(&mpy_kv_del_obj) },
    { MP_ROM_QSTR(MP_QSTR_kv_list), MP_ROM_PTR(&mpy_kv_list_obj) },
    { MP_ROM_QSTR(MP_QSTR_stats), MP_ROM_PTR(&mpy_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_reset_stats), MP_ROM_PTR(&mpy_reset_stats_obj) },
    { MP_ROM_QSTR(MP_QSTR_diag), MP_ROM_PTR(&mpy_diag_obj) },
    { MP_ROM_QSTR(MP_QSTR_save_state), MP_ROM_PTR(&mpy_save_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_load_state), MP_ROM_PTR(&mpy_load_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_init), MP_ROM_PTR(&mpy_radio_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_deinit), MP_ROM_PTR(&mpy_radio_deinit_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_status), MP_ROM_PTR(&mpy_radio_status_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_set_frequency), MP_ROM_PTR(&mpy_radio_set_frequency_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_set_modem), MP_ROM_PTR(&mpy_radio_set_modem_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_set_preamble), MP_ROM_PTR(&mpy_radio_set_preamble_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_set_tx_power), MP_ROM_PTR(&mpy_radio_set_tx_power_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_set_rx_duty_cycle), MP_ROM_PTR(&mpy_radio_set_rx_duty_cycle_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_set_int_thresh), MP_ROM_PTR(&mpy_radio_set_int_thresh_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_set_agc_reset_interval), MP_ROM_PTR(&mpy_radio_set_agc_reset_interval_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_sleep), MP_ROM_PTR(&mpy_radio_sleep_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_standby), MP_ROM_PTR(&mpy_radio_standby_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_set_rx_boost), MP_ROM_PTR(&mpy_radio_set_rx_boost_obj) },
    { MP_ROM_QSTR(MP_QSTR_radio_poll), MP_ROM_PTR(&mpy_radio_poll_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_name), MP_ROM_PTR(&mpy_set_name_obj) },
    { MP_ROM_QSTR(MP_QSTR_get_name), MP_ROM_PTR(&mpy_get_name_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_radio), MP_ROM_PTR(&mpy_set_radio_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_preamble), MP_ROM_PTR(&mpy_set_preamble_obj) },
    { MP_ROM_QSTR(MP_QSTR_channel_get_at), MP_ROM_PTR(&mpy_channel_get_at_obj) },
    { MP_ROM_QSTR(MP_QSTR_channel_set_at), MP_ROM_PTR(&mpy_channel_set_at_obj) },
    { MP_ROM_QSTR(MP_QSTR_pubkey), MP_ROM_PTR(&mpy_pubkey_obj) },
    { MP_ROM_QSTR(MP_QSTR_can_sign), MP_ROM_PTR(&mpy_can_sign_obj) },
    { MP_ROM_QSTR(MP_QSTR_sign), MP_ROM_PTR(&mpy_sign_obj) },
    { MP_ROM_QSTR(MP_QSTR_shared_secret), MP_ROM_PTR(&mpy_shared_secret_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_encrypt_then_mac), MP_ROM_PTR(&mpy_crypto_encrypt_then_mac_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_mac_then_decrypt), MP_ROM_PTR(&mpy_crypto_mac_then_decrypt_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_hmac_sha256), MP_ROM_PTR(&mpy_crypto_hmac_sha256_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_verify), MP_ROM_PTR(&mpy_crypto_verify_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_ed25519_public), MP_ROM_PTR(&mpy_crypto_ed25519_public_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_ed25519_public_from_private), MP_ROM_PTR(&mpy_crypto_ed25519_public_from_private_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_ed25519_shared_secret_from_private), MP_ROM_PTR(&mpy_crypto_ed25519_shared_secret_from_private_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_ed25519_sign), MP_ROM_PTR(&mpy_crypto_ed25519_sign_obj) },
    { MP_ROM_QSTR(MP_QSTR_crypto_ed25519_shared_secret), MP_ROM_PTR(&mpy_crypto_ed25519_shared_secret_obj) },
    { MP_ROM_QSTR(MP_QSTR_EVENT_RX), MP_ROM_INT(MCMPY_EVENT_RX) },
    { MP_ROM_QSTR(MP_QSTR_EVENT_TX), MP_ROM_INT(MCMPY_EVENT_TX) },
    { MP_ROM_QSTR(MP_QSTR_EVENT_TIMER), MP_ROM_INT(MCMPY_EVENT_TIMER) },
    { MP_ROM_QSTR(MP_QSTR_RX_FLAG_FORWARDED), MP_ROM_INT(MCMPY_RX_FLAG_FORWARDED) },
    { MP_ROM_QSTR(MP_QSTR_RX_FLAG_DROPPED_GATE), MP_ROM_INT(MCMPY_RX_FLAG_DROPPED_GATE) },
    { MP_ROM_QSTR(MP_QSTR_RX_FLAG_LOCAL), MP_ROM_INT(MCMPY_RX_FLAG_LOCAL) },
    { MP_ROM_QSTR(MP_QSTR_RX_FLAG_DIRECT_FORWARDED), MP_ROM_INT(MCMPY_RX_FLAG_DIRECT_FORWARDED) },
    { MP_ROM_QSTR(MP_QSTR_RX_FLAG_DUPLICATE), MP_ROM_INT(MCMPY_RX_FLAG_DUPLICATE) },
    { MP_ROM_QSTR(MP_QSTR_ACTION_DROP), MP_ROM_INT(MCMPY_ACTION_DROP) },
    { MP_ROM_QSTR(MP_QSTR_ACTION_PASS), MP_ROM_INT(MCMPY_ACTION_PASS) },
    { MP_ROM_QSTR(MP_QSTR_ROUTE_FLOOD), MP_ROM_INT(MCMPY_ROUTE_FLOOD) },
    { MP_ROM_QSTR(MP_QSTR_ROUTE_DIRECT), MP_ROM_INT(MCMPY_ROUTE_DIRECT) },
};
static MP_DEFINE_CONST_DICT(mpy_mcmpy_module_globals, mpy_mcmpy_module_globals_table);

const mp_obj_module_t mpy_mcmpy_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&mpy_mcmpy_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR__mcmpy, mpy_mcmpy_module);
