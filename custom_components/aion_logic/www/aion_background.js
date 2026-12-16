/* Aion Logic™ - Autonome Dynamische Achtergrond Engine */
console.info("%c AION LOGIC: Dynamic Background Engine initialized ", "color: #78b7bb; font-weight: bold; background: #161616; padding: 4px; border-radius: 4px;");

function setAionBackground(url) {
    if (!url || url.includes("unavailable") || url.includes("unknown")) return;
    
    // Oplossing voor mobiele WebViews: vaste div i.p.v. background-attachment op body
    let bgDiv = document.getElementById("aion-dynamic-bg");
    if (!bgDiv) {
        bgDiv = document.createElement("div");
        bgDiv.id = "aion-dynamic-bg";
        Object.assign(bgDiv.style, {
            position: "fixed", top: "0", left: "0",
            width: "100vw", height: "100vh", zIndex: "-1",
            backgroundSize: "cover", backgroundPosition: "center",
            backgroundRepeat: "no-repeat", backgroundColor: "#161616",
            pointerEvents: "none",
            transition: "background-image 0.8s ease-in-out"
        });
        document.body.appendChild(bgDiv);
        
        // Maak HA core transparant zodat de div zichtbaar is
        document.body.style.setProperty('background', 'transparent', 'important');
        document.body.style.setProperty('background-color', 'transparent', 'important');
    }
    
    bgDiv.style.backgroundImage = `url("${url}")`;
}

const AION_BG_ENTITY_ID = 'sensor.aion_logic_background_url';

function initAionBackgroundListener(attempt = 0) {
    if (!window.hassConnection) {
        if (attempt < 120) {
            setTimeout(() => initAionBackgroundListener(attempt + 1), Math.min(2000, 500 + attempt * 50));
        }
        return;
    }

    window.hassConnection.then(({ conn }) => {
        const fallbackToStateChanged = () => {
            conn.sendMessagePromise({ type: 'get_states' }).then((states) => {
                const bgState = states.find(s => s.entity_id === AION_BG_ENTITY_ID);
                if (bgState && bgState.state) setAionBackground(bgState.state);
            });

            conn.subscribeEvents((event) => {
                if (
                    event && event.data &&
                    event.data.entity_id === AION_BG_ENTITY_ID &&
                    event.data.new_state && event.data.new_state.state
                ) {
                    setAionBackground(event.data.new_state.state);
                }
            }, 'state_changed');
        };

        if (typeof conn.subscribeMessage !== 'function') {
            fallbackToStateChanged();
            return;
        }

        // Gerichte entity-subscriptie voorkomt verwerking van alle HA state_changed events
        conn.subscribeMessage((msg) => {
            const added = msg && msg.a && msg.a[AION_BG_ENTITY_ID];
            const changed = msg && msg.c && msg.c[AION_BG_ENTITY_ID] && msg.c[AION_BG_ENTITY_ID]['+'];
            const newState = (changed && changed.s) || (added && added.s);
            if (newState) setAionBackground(newState);
        }, {
            type: 'subscribe_entities',
            entity_ids: [AION_BG_ENTITY_ID]
        }).catch(fallbackToStateChanged);
        });
}

// Verbind direct met de officiële Home Assistant WebSocket API
initAionBackgroundListener();
