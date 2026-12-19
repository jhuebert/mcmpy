add_library(usermod_mcmpy INTERFACE)

target_sources(usermod_mcmpy INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mcmpy_module.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_kernel.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_packet.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_sha256.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_sx1262.c
    ${CMAKE_CURRENT_LIST_DIR}/../../src/mcmpy_radio_loop.c
)

target_include_directories(usermod_mcmpy INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/../../include
)

target_link_libraries(usermod INTERFACE usermod_mcmpy)
