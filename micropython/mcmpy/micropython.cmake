add_library(usermod_mcmpy INTERFACE)

target_sources(usermod_mcmpy INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mcmpy_module.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_kernel.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_crypto.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_packet.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_sha256.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_sx1262.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_radio_loop.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/ed25519/fe.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/ed25519/ge.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/ed25519/sc.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/ed25519/sha512.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/ed25519/keypair.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/ed25519/sign.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/ed25519/verify.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/ed25519/key_exchange.c
)

target_include_directories(usermod_mcmpy INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/../../include
    ${CMAKE_CURRENT_LIST_DIR}/../../src
)

target_compile_definitions(usermod_mcmpy INTERFACE ED25519_NO_SEED=1 MCMPY_ESP32=1 ESP_PLATFORM=1)

target_link_libraries(usermod INTERFACE usermod_mcmpy)
