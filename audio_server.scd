(
// Configura el puerto UDP para escuchar (por defecto 57120)
thisProcess.openUDPPort(57120);

// Arranca el servidor de audio (scsynth)
s.waitForBoot({
    var bA, bB; // Buffers para Player A y B
    var synthA, synthB, masterSynth; // Synths
    var busA, busB;
    var currentPan = -1; // -1 = Player A, 1 = Player B
    
    // Asignación de buses estéreo para enrutamiento
    busA = Bus.audio(s, 2);
    busB = Bus.audio(s, 2);

    // Inicialización de buffers como nil
    bA = nil;
    bB = nil;

    // ----------------------------------------------------
    // SynthDef para la reproducción de cada canal
    // ----------------------------------------------------
    SynthDef(\player, { |out=0, bufnum=0, rate=1.0, gate=1, startPos=0|
        // PlayBuf con control de rate básico. loop: 0 para no loopear.
        var sig = PlayBuf.ar(2, bufnum, BufRateScale.kr(bufnum) * rate, startPos: startPos, loop: 0, doneAction: 2);
        // Envelope para evitar clicks al parar manualmente
        var env = EnvGen.kr(Env.asr(0.01, 1, 0.01), gate, doneAction: 2);
        Out.ar(out, sig * env);
    }).add;

    SynthDef(\loopPlayer, { |out=0, bufnum=0, rate=1.0, startSec=0, loopSec=1.0, gate=1|
        var sr = BufSampleRate.kr(bufnum);
        var startFrame = startSec * sr;
        var endFrame = min((startSec + loopSec) * sr, BufFrames.kr(bufnum) - 2);
        var phase = Phasor.ar(0, BufRateScale.kr(bufnum) * rate, startFrame, endFrame, startFrame);
        var sig = BufRd.ar(2, bufnum, phase, loop: 1);
        var env = EnvGen.kr(Env.asr(0.005, 1, 0.02), gate, doneAction: 2);
        Out.ar(out, sig * env);
    }).add;

    // ----------------------------------------------------
    // SynthDef Maestro para Crossfade Equal-Power
    // ----------------------------------------------------
    SynthDef(\masterXfade, { |out=0, inA=0, inB=0, startPan=(-1), targetPan=(-1), fadeTime=1.0, t_trig=0|
        var sigA = In.ar(inA, 2);
        var sigB = In.ar(inB, 2);
        
        // EnvGen con curva sinusoidal (\sine) para hacer el paneo dinámico.
        // Se ejecuta al recibir el trigger (t_trig).
        var panEnv = EnvGen.kr(Env([startPan, targetPan], [fadeTime], \sine), t_trig);
        
        // Crossfade Equal-Power entre la señal A y la B.
        var mixed = XFade2.ar(sigA, sigB, panEnv);
        
        Out.ar(out, mixed);
    }).add;

    s.sync;

    // Instanciar el Synth Maestro escuchando en los buses A y B
    // FIX: Pasar busA.index / busB.index explícitamente para evitar ambigüedad
    // cuando el servidor se reinicia o hay otros buses activos.
    masterSynth = Synth(\masterXfade, [\inA, busA.index, \inB, busB.index, \out, 0, \startPan, -1, \targetPan, -1, \t_trig, 0]);

    // ----------------------------------------------------
    // OSCdefs (Comunicaciones)
    // ----------------------------------------------------
    
    // 1. Ping / Pong
    OSCdef(\ping, { |msg, time, addr, recvPort|
        addr.sendMsg("/pong");
    }, '/ping');

    // 2. Load
    OSCdef(\load, { |msg, time, addr, recvPort|
        var canal = msg[1].asString;
        var filepath = msg[2].asString;
        
        if(canal == "A", {
            if(bA.notNil, { bA.free }); // Liberar memoria previa
            Buffer.read(s, filepath, action: { |buf|
                bA = buf; // Reasignar al terminar la carga
                // Responder asíncronamente al terminar de cargar
                addr.sendMsg("/done", "A");
            });
        }, {
            if(canal == "B", {
                if(bB.notNil, { bB.free });
                Buffer.read(s, filepath, action: { |buf|
                    bB = buf; // Reasignar al terminar la carga
                    addr.sendMsg("/done", "B");
                });
            });
        });
    }, '/load');

    // 3. Play
    OSCdef(\play, { |msg, time, addr, recvPort|
        var canal = msg[1].asString;
        var rate = if(msg.size > 2, { msg[2].asFloat }, { 1.0 }); // Rate opcional
        
        if(canal == "A", {
            if(synthA.notNil, { synthA.free }); // Apagar anterior si existe
            synthA = Synth(\player, [\bufnum, bA.bufnum, \rate, rate, \out, busA]);
        }, {
            if(canal == "B", {
                if(synthB.notNil, { synthB.free }); // Apagar anterior si existe
                synthB = Synth(\player, [\bufnum, bB.bufnum, \rate, rate, \out, busB]);
            });
        });
    }, '/play');

    // 3b. Loop segmentado por segundos para fills y premezclas aprendidas.
    OSCdef(\loop, { |msg, time, addr, recvPort|
        var canal = msg[1].asString;
        var startSec = if(msg.size > 2, { msg[2].asFloat }, { 0.0 });
        var loopSec = if(msg.size > 3, { msg[3].asFloat }, { 1.0 });
        var rate = if(msg.size > 4, { msg[4].asFloat }, { 1.0 });

        if(canal == "A", {
            if(synthA.notNil, { synthA.free });
            synthA = Synth(\loopPlayer, [\bufnum, bA.bufnum, \rate, rate, \startSec, startSec, \loopSec, loopSec, \out, busA]);
        }, {
            if(canal == "B", {
                if(synthB.notNil, { synthB.free });
                synthB = Synth(\loopPlayer, [\bufnum, bB.bufnum, \rate, rate, \startSec, startSec, \loopSec, loopSec, \out, busB]);
            });
        });
    }, '/loop');

    // 4. Crossfade Atómico
    // FIX: Fusionar /xfade_set y /xfade_go en un solo OSCdef para eliminar
    // la race condition de un tick de control-rate entre set() y trigger.
    // Con un solo callback, startPan y t_trig se procesan en el mismo bloque
    // de control del servidor, garantizando atomicidad.
    OSCdef(\xfade, { |msg, time, addr, recvPort|
        var targetPan = msg[1].asFloat;
        var durSecs = msg[2].asFloat;

        masterSynth.set(
            \startPan, currentPan,
            \targetPan, targetPan,
            \fadeTime, durSecs
        );

        currentPan = targetPan; // Actualizar el estado del paneo local

        // Disparar el EnvGen en el mismo callback — atómico
        masterSynth.set(\t_trig, 1);
    }, '/xfade');

    "Audio Server Ready! Sclang escuchando en el puerto 57120.".postln;
});
)
