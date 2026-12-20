#include <stdint.h>
#include "nrf.h"
#include "nrf_gpio.h"

/* T1000-E early init: enable DC/DC and keep peripheral rails off at boot. */
void T1000E_board_early_init(void) {
    NRF_POWER->DCDCEN = 1;

    const uint8_t outputs_off[] = {4, 37, 38, 39, 43, 47, 8, 44, 15};
    for (unsigned i = 0; i < sizeof(outputs_off); i++) {
        nrf_gpio_cfg_output(outputs_off[i]);
        nrf_gpio_pin_clear(outputs_off[i]);
    }
    nrf_gpio_cfg_output(24); /* green LED */
    nrf_gpio_pin_clear(24);
    nrf_gpio_cfg_input(6, NRF_GPIO_PIN_NOPULL); /* user button, active high */
    nrf_gpio_cfg_input(46, NRF_GPIO_PIN_PULLUP); /* GPS_RESETB */
}
