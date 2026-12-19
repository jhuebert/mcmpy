/*
 * _mcmpy — MicroPython binding for the mcmpy C kernel.
 *
 * The module is intentionally low-level: the frozen `mcmpy` Python package
 * turns these primitives into decorators, handles, config and async dispatch.
 */
#include "py/runtime.h"
#include "py/obj.h"
#include "py/nlr.h"

#include "mcmpy.h"

#include <stdlib.h>
#include <string.h>

static mcmpy_kernel_t *g_kernel = NULL;
static mp_obj_t g_tx_cb = MP_OBJ_NULL;
static mp_obj_t g_gate_cb = MP_OBJ_NULL;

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

static void mpy_tx_cb(void *ctx, const uint8_t *frame, size_t len, uint32_t airtime_ms) {
    (void)ctx;
    if (g_tx_cb == MP_OBJ_NULL) {
        return;
    }
    nlr_buf_t nlr;
    if (nlr_push(&nlr) == 0) {
        mp_obj_t args[2] = {
            mp_obj_new_bytes(frame, len),
            mp_obj_new_int_from_uint(airtime_ms),
        };
        mp_call_function_n_kw(g_tx_cb, 2, 0, args);
        nlr_pop();
    } else {
        /* Keep the radio/kernel running if an app callback raises. */
    }
}

static int mpy_gate_cb(void *ctx, const uint8_t *frame, size_t len, int16_t snr_q4, int16_t rssi,
                       uint8_t route, uint8_t payload_type, uint32_t timestamp_ms) {
    (void)ctx;
    if (g_gate_cb == MP_OBJ_NULL) {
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
        mp_obj_t res = mp_call_function_n_kw(g_gate_cb, 6, 0, args);
        if (mp_obj_is_int(res)) {
            action = mp_obj_get_int(res);
        }
        nlr_pop();
    }
    return action == MCMPY_ACTION_DROP ? MCMPY_ACTION_DROP : MCMPY_ACTION_PASS;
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
    if (g_kernel == NULL) {
        g_kernel = mcmpy_kernel_create();
        if (g_kernel == NULL) {
            mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("mcmpy kernel allocation failed"));
        }
    } else {
        if (mcmpy_kernel_init(g_kernel, mcmpy_kernel_size()) == NULL) {
            mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("mcmpy kernel init failed"));
        }
    }
    g_tx_cb = MP_OBJ_NULL;
    g_gate_cb = MP_OBJ_NULL;
    mcmpy_kernel_set_identity(g_kernel, pub, name);
    mcmpy_kernel_set_radio(g_kernel, (uint32_t)mp_obj_get_int(freq_obj), (uint32_t)mp_obj_get_int(bw_obj),
                           (uint8_t)mp_obj_get_int(sf_obj), (uint8_t)mp_obj_get_int(cr_obj));
    mcmpy_kernel_set_tx_cb(g_kernel, NULL, NULL);
    mcmpy_kernel_set_gate_cb(g_kernel, NULL, NULL);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(mpy_init_obj, 6, 6, mpy_init);

static mp_obj_t mpy_set_tx_callback(mp_obj_t cb_obj) {
    require_kernel();
    if (cb_obj == mp_const_none) {
        g_tx_cb = MP_OBJ_NULL;
        mcmpy_kernel_set_tx_cb(g_kernel, NULL, NULL);
    } else {
        g_tx_cb = cb_obj;
        mcmpy_kernel_set_tx_cb(g_kernel, mpy_tx_cb, NULL);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_tx_callback_obj, mpy_set_tx_callback);

static mp_obj_t mpy_set_gate(mp_obj_t cb_obj) {
    require_kernel();
    if (cb_obj == mp_const_none) {
        g_gate_cb = MP_OBJ_NULL;
        mcmpy_kernel_set_gate_cb(g_kernel, NULL, NULL);
    } else {
        g_gate_cb = cb_obj;
        mcmpy_kernel_set_gate_cb(g_kernel, mpy_gate_cb, NULL);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_set_gate_obj, mpy_set_gate);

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
    mcmpy_kernel_tick(g_kernel, (uint32_t)mp_obj_get_int(now_obj));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mpy_tick_obj, mpy_tick);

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
    mp_obj_t items[5];
    items[0] = mp_obj_new_bytes(c->pubkey, MCMPY_PUBKEY_SIZE);
    items[1] = mp_obj_new_str(c->name, strlen(c->name));
    items[2] = mp_obj_new_int(c->type);
    items[3] = mp_obj_new_int(c->flags);
    items[4] = mp_obj_new_int_from_uint(c->last_seen);
    return mp_obj_new_tuple(5, items);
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
    mp_obj_t items[15] = {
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
    };
    return mp_obj_new_tuple(15, items);
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_stats_obj, mpy_stats);

static mp_obj_t mpy_reset_stats(void) {
    require_kernel();
    mcmpy_kernel_reset_stats(g_kernel);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(mpy_reset_stats_obj, mpy_reset_stats);


static mp_obj_t mpy_save_state(void) {
    require_kernel();
    int need = mcmpy_kernel_save(g_kernel, NULL, 0);
    if (need <= 0) {
        return mp_const_none;
    }
    uint8_t *buf = (uint8_t *)malloc((size_t)need);
    if (!buf) {
        mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("snapshot allocation failed"));
    }
    int rc = mcmpy_kernel_save(g_kernel, buf, (size_t)need);
    if (rc < 0) {
        free(buf);
        return mp_const_none;
    }
    mp_obj_t out = mp_obj_new_bytes(buf, (size_t)rc);
    free(buf);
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

static const mp_rom_map_elem_t mpy_mcmpy_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR__mcmpy) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&mpy_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_tx_callback), MP_ROM_PTR(&mpy_set_tx_callback_obj) },
    { MP_ROM_QSTR(MP_QSTR_set_gate), MP_ROM_PTR(&mpy_set_gate_obj) },
    { MP_ROM_QSTR(MP_QSTR_inject_rx), MP_ROM_PTR(&mpy_inject_rx_obj) },
    { MP_ROM_QSTR(MP_QSTR_tick), MP_ROM_PTR(&mpy_tick_obj) },
    { MP_ROM_QSTR(MP_QSTR_pop_event), MP_ROM_PTR(&mpy_pop_event_obj) },
    { MP_ROM_QSTR(MP_QSTR_send_raw), MP_ROM_PTR(&mpy_send_raw_obj) },
    { MP_ROM_QSTR(MP_QSTR_send_packet), MP_ROM_PTR(&mpy_send_packet_obj) },
    { MP_ROM_QSTR(MP_QSTR_timer_add), MP_ROM_PTR(&mpy_timer_add_obj) },
    { MP_ROM_QSTR(MP_QSTR_timer_cancel), MP_ROM_PTR(&mpy_timer_cancel_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_add), MP_ROM_PTR(&mpy_contact_add_obj) },
    { MP_ROM_QSTR(MP_QSTR_contacts), MP_ROM_PTR(&mpy_contacts_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_find), MP_ROM_PTR(&mpy_contact_find_obj) },
    { MP_ROM_QSTR(MP_QSTR_contact_remove), MP_ROM_PTR(&mpy_contact_remove_obj) },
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
    { MP_ROM_QSTR(MP_QSTR_save_state), MP_ROM_PTR(&mpy_save_state_obj) },
    { MP_ROM_QSTR(MP_QSTR_load_state), MP_ROM_PTR(&mpy_load_state_obj) },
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
