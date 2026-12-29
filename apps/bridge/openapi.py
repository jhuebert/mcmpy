"""OpenAPI 3.1 description for the mcmpy Bridge API.

Kept in Python so the spec and the route implementation stay in one app
package. The document is served at /api/v1/openapi.json and can be copied
into client test fixtures.
"""

API_VERSION = 1
APP_VERSION = "1.0.0"
DEFAULT_PORT = 8600


def _schema(ref=None, **fields):
    if ref:
        fields["$ref"] = ref
    return fields


def build(port=DEFAULT_PORT):
    """Return the OpenAPI document for the Bridge app HTTP API."""
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "mcmpy Bridge API",
            "version": "1.0.0",
            "description": (
                "Local HTTP API for the mcmpy Bridge app. It exposes a "
                "headless MeshCore companion, contacts, channels, message "
                "sending and an event stream. Send a paired bearer token in "
                "the Authorization header."
            ),
        },
        "servers": [
            {"url": "http://<device>:<port>", "variables": {
                "device": {"default": "mcmpy-node.local"},
                "port": {"default": str(int(port))},
            }},
        ],
        "security": [{"bearerAuth": []}],
        "tags": [
            {"name": "system"},
            {"name": "messages"},
            {"name": "contacts"},
            {"name": "channels"},
            {"name": "events"},
        ],
        "paths": {
            "/api/v1/status": {
                "get": {
                    "tags": ["system"],
                    "summary": "Device, bridge node, API and capability status",
                    "security": [{"bearerAuth": []}],
                    "responses": {
                        "200": {
                            "description": "Current status",
                            "content": {"application/json": {"schema": {
                                "type": "object",
                            }}},
                        },
                        "401": {"$ref": "#/components/responses/Unauthorized"},
                    },
                },
            },
            "/api/v1/pair": {
                "post": {
                    "tags": ["system"],
                    "summary": "Exchange a pairing code for an API token",
                    "security": [],
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {
                            "type": "object",
                            "required": ["code"],
                            "properties": {
                                "code": {"type": "string", "description":
                                         "Short pairing code shown in the Bridge app UI"},
                                "client": {"type": "string", "maxLength": 64},
                            },
                        }}},
                    },
                    "responses": {
                        "200": {
                            "description": "Token created",
                            "content": {"application/json": {"schema": {
                                "$ref": "#/components/schemas/PairedToken"
                            }}},
                        },
                        "400": {"$ref": "#/components/responses/BadRequest"},
                        "401": {"$ref": "#/components/responses/Unauthorized"},
                    },
                },
            },
            "/api/v1/preferences": {
                "get": {
                    "tags": ["system"],
                    "summary": "Read message exposure preferences",
                    "responses": {
                        "200": {
                            "description": "Exposure preferences",
                            "content": {"application/json": {"schema": {
                                "$ref": "#/components/schemas/Preferences"
                            }}},
                        },
                    },
                },
                "put": {
                    "tags": ["system"],
                    "summary": "Set channel allowlist and direct-message exposure",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {
                            "$ref": "#/components/schemas/Preferences"
                        }}},
                    },
                    "responses": {
                        "200": {
                            "description": "Updated preferences",
                            "content": {"application/json": {"schema": {
                                "$ref": "#/components/schemas/Preferences"
                            }}},
                        },
                        "400": {"$ref": "#/components/responses/BadRequest"},
                        "403": {"$ref": "#/components/responses/Forbidden"},
                    },
                },
            },
            "/api/v1/channels": {
                "get": {
                    "tags": ["channels"],
                    "summary": "List configured channels",
                    "responses": {
                        "200": {
                            "description": "Channels",
                            "content": {"application/json": {"schema": {
                                "type": "object",
                                "properties": {"channels": {
                                    "type": "array",
                                    "items": {"$ref": "#/components/schemas/Channel"},
                                }},
                            }}},
                        },
                    },
                },
                "post": {
                    "tags": ["channels"],
                    "summary": "Add a channel",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {
                            "type": "object",
                            "required": ["name"],
                            "properties": {
                                "name": {"type": "string"},
                                "psk": {"type": "string", "description":
                                        "Optional hex key for a private channel"},
                            },
                        }}},
                    },
                    "responses": {
                        "201": {"description": "Channel added"},
                        "400": {"$ref": "#/components/responses/BadRequest"},
                        "403": {"$ref": "#/components/responses/Forbidden"},
                        "409": {"$ref": "#/components/responses/Conflict"},
                    },
                },
            },
            "/api/v1/channels/{name}": {
                "delete": {
                    "tags": ["channels"],
                    "summary": "Remove a channel by name",
                    "parameters": [{
                        "name": "name", "in": "path", "required": True,
                        "schema": {"type": "string"},
                    }],
                    "responses": {
                        "200": {"description": "Channel removed"},
                        "403": {"$ref": "#/components/responses/Forbidden"},
                        "404": {"$ref": "#/components/responses/NotFound"},
                    },
                },
            },
            "/api/v1/contacts": {
                "get": {
                    "tags": ["contacts"],
                    "summary": "List contacts",
                    "responses": {
                        "200": {
                            "description": "Contacts",
                            "content": {"application/json": {"schema": {
                                "type": "object",
                                "properties": {"contacts": {
                                    "type": "array",
                                    "items": {"$ref": "#/components/schemas/Contact"},
                                }},
                            }}},
                        },
                    },
                },
                "post": {
                    "tags": ["contacts"],
                    "summary": "Add a contact",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {
                            "type": "object",
                            "required": ["name", "pubkey"],
                            "properties": {
                                "name": {"type": "string", "maxLength": 31},
                                "pubkey": {"type": "string", "minLength": 64, "maxLength": 64},
                                "type": {"type": "integer", "minimum": 0, "maximum": 255},
                            },
                        }}},
                    },
                    "responses": {
                        "201": {"description": "Contact added"},
                        "400": {"$ref": "#/components/responses/BadRequest"},
                        "403": {"$ref": "#/components/responses/Forbidden"},
                        "409": {"$ref": "#/components/responses/Conflict"},
                    },
                },
            },
            "/api/v1/contacts/{pubkey}": {
                "delete": {
                    "tags": ["contacts"],
                    "summary": "Remove a contact by public key",
                    "parameters": [{
                        "name": "pubkey", "in": "path", "required": True,
                        "schema": {"type": "string"},
                    }],
                    "responses": {
                        "200": {"description": "Contact removed"},
                        "403": {"$ref": "#/components/responses/Forbidden"},
                        "404": {"$ref": "#/components/responses/NotFound"},
                    },
                },
            },
            "/api/v1/messages": {
                "post": {
                    "tags": ["messages"],
                    "summary": "Send a channel message or direct message",
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {
                            "$ref": "#/components/schemas/SendMessageRequest"
                        }}},
                    },
                    "responses": {
                        "200": {
                            "description": "Message accepted or idempotent replay",
                            "content": {"application/json": {"schema": {
                                "$ref": "#/components/schemas/SendMessageResponse"
                            }}},
                        },
                        "400": {"$ref": "#/components/responses/BadRequest"},
                        "403": {"$ref": "#/components/responses/Forbidden"},
                        "404": {"$ref": "#/components/responses/NotFound"},
                    },
                },
            },
            "/api/v1/events": {
                "get": {
                    "tags": ["events"],
                    "summary": "Read buffered events after a cursor",
                    "parameters": [
                        {"name": "since", "in": "query", "schema": {"type": "integer", "default": 0}},
                        {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 64}},
                    ],
                    "responses": {
                        "200": {
                            "description": "Event batch",
                            "content": {"application/json": {"schema": {
                                "$ref": "#/components/schemas/EventBatch"
                            }}},
                        },
                    },
                },
            },
            "/api/v1/events/stream": {
                "get": {
                    "tags": ["events"],
                    "summary": "Server-Sent Events stream with cursor support",
                    "parameters": [
                        {"name": "since", "in": "query", "schema": {"type": "integer", "default": 0}},
                    ],
                    "responses": {
                        "200": {
                            "description": "text/event-stream of event envelopes",
                            "content": {"text/event-stream": {"schema": {
                                "type": "string"
                            }}},
                        },
                    },
                },
            },
            "/api/v1/openapi.json": {
                "get": {
                    "tags": ["system"],
                    "summary": "This OpenAPI document",
                    "security": [],
                    "responses": {"200": {"description": "OpenAPI document"}},
                },
            },
        },
        "components": {
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "mcmpy API token",
                },
            },
            "responses": {
                "BadRequest": {
                    "description": "Invalid request",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
                },
                "Unauthorized": {
                    "description": "Missing or invalid token",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
                },
                "Forbidden": {
                    "description": "Token lacks the required scope",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
                },
                "NotFound": {
                    "description": "Resource not found",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
                },
                "Conflict": {
                    "description": "Resource already exists",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
                },
            },
            "schemas": {
                "Error": {
                    "type": "object",
                    "required": ["error"],
                    "properties": {"error": {"type": "string"}},
                },
                "Preferences": {
                    "type": "object",
                    "required": ["channels", "allow_dms"],
                    "properties": {
                        "channels": {"type": "array", "items": {"type": "string"}},
                        "allow_dms": {"type": "boolean"},
                    },
                },
                "Channel": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "hash": {"type": "string"},
                        "kind": {"type": "string", "enum": ["hashtag", "private"]},
                    },
                },
                "Contact": {
                    "type": "object",
                    "properties": {
                        "pubkey": {"type": "string"},
                        "name": {"type": "string"},
                        "type": {"type": "integer"},
                        "flags": {"type": "integer"},
                        "last_seen": {"type": "integer"},
                        "last_advert": {"type": "integer"},
                        "latitude": {"type": "number"},
                        "longitude": {"type": "number"},
                        "path": {"type": "string"},
                    },
                },
                "SendMessageRequest": {
                    "type": "object",
                    "required": ["kind", "text"],
                    "properties": {
                        "kind": {"type": "string", "enum": ["channel", "dm"]},
                        "channel": {"type": "string"},
                        "contact": {"type": "string",
                                    "description": "Contact public key hex or name for DMs"},
                        "text": {"type": "string"},
                        "sender_name": {"type": "string"},
                        "idempotency_key": {"type": "string", "maxLength": 128},
                    },
                },
                "SendMessageResponse": {
                    "type": "object",
                    "properties": {
                        "ok": {"type": "boolean"},
                        "message_id": {"type": "string"},
                        "kind": {"type": "string"},
                        "target": {"type": "string"},
                        "accepted": {"type": "boolean"},
                        "duplicate": {"type": "boolean"},
                    },
                },
                "Event": {
                    "type": "object",
                    "properties": {
                        "seq": {"type": "integer"},
                        "type": {"type": "string"},
                        "time": {"type": "string"},
                        "data": {"type": "object"},
                    },
                },
                "EventBatch": {
                    "type": "object",
                    "properties": {
                        "generation": {"type": "string"},
                        "events": {"type": "array", "items": {"$ref": "#/components/schemas/Event"}},
                        "next": {"type": "integer"},
                        "gap": {"type": "boolean"},
                        "dropped": {"type": "integer"},
                    },
                },
                "PairedToken": {
                    "type": "object",
                    "properties": {
                        "token": {"type": "string"},
                        "token_id": {"type": "string"},
                        "name": {"type": "string"},
                        "scopes": {"type": "array", "items": {"type": "string"}},
                    },
                },
            },
        },
    }
