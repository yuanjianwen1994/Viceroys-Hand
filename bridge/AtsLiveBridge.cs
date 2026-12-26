using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;
using Newtonsoft.Json;
using UnityEngine;
using UnityEngine.SceneManagement;
using Eremite;
using Eremite.Buildings;
using Eremite.Controller;
using Eremite.Model;
using Eremite.Model.Configs;
using Eremite.Model.Effects;
using Eremite.Model.Orders;
using Eremite.Model.State;
using Eremite.Services;
using Eremite.WorldMap;

namespace Doorstop
{
    public static class Entrypoint
    {
        private static int _started = 0;

        public static void Start()
        {
            if (Interlocked.Exchange(ref _started, 1) != 0) return;
            try
            {
                AtsLiveBridge.BridgeLog.Init();
                AtsLiveBridge.BridgeLog.Write("Doorstop.Entrypoint.Start invoked.");
                if (!TryHookUnity())
                {
                    AppDomain.CurrentDomain.AssemblyLoad += OnAssemblyLoad;
                }
            }
            catch (Exception ex)
            {
                AtsLiveBridge.BridgeLog.Write("Entrypoint error: " + ex);
            }
        }

        private static void OnAssemblyLoad(object sender, AssemblyLoadEventArgs args)
        {
            try
            {
                var name = args.LoadedAssembly.GetName().Name;
                if (name == "UnityEngine.CoreModule" || name == "Assembly-CSharp")
                {
                    if (TryHookUnity())
                    {
                        AppDomain.CurrentDomain.AssemblyLoad -= OnAssemblyLoad;
                    }
                }
            }
            catch { }
        }

        private static int _hooked = 0;
        private static bool TryHookUnity()
        {
            if (_hooked != 0) return true;
            try
            {
                // Verify UnityEngine.SceneManagement is loaded before subscribing
                SceneManager.sceneLoaded += OnSceneLoaded;
                Interlocked.Exchange(ref _hooked, 1);
                AtsLiveBridge.BridgeLog.Write("Hooked SceneManager.sceneLoaded.");
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static int _spawned = 0;
        private static void OnSceneLoaded(Scene scene, LoadSceneMode mode)
        {
            if (Interlocked.Exchange(ref _spawned, 1) != 0) return;
            try
            {
                var go = new GameObject("AtsAdvisorBridgeHost");
                UnityEngine.Object.DontDestroyOnLoad(go);
                go.hideFlags = HideFlags.HideAndDontSave;
                go.AddComponent<AtsLiveBridge.BridgeBehaviour>();
                AtsLiveBridge.BridgeLog.Write("Spawned BridgeBehaviour on scene: " + scene.name);
            }
            catch (Exception ex)
            {
                Interlocked.Exchange(ref _spawned, 0);
                AtsLiveBridge.BridgeLog.Write("Spawn error: " + ex);
            }
        }
    }
}

namespace AtsLiveBridge
{
    internal static class BridgeLog
    {
        private static readonly object LockObj = new object();
        private static string _logPath;

        public static void Init()
        {
            try
            {
                var dir = Path.GetDirectoryName(typeof(BridgeLog).Assembly.Location) ?? ".";
                _logPath = Path.Combine(dir, "bridge.log");
                File.WriteAllText(_logPath, "[" + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "] ATS Live Bridge starting\r\n", Encoding.UTF8);
            }
            catch { }
        }

        public static void Write(string msg)
        {
            try
            {
                if (string.IsNullOrEmpty(_logPath)) return;
                lock (LockObj)
                {
                    File.AppendAllText(_logPath, "[" + DateTime.Now.ToString("HH:mm:ss") + "] " + msg + "\r\n", Encoding.UTF8);
                }
            }
            catch { }
        }
    }

    public sealed class BridgeBehaviour : MonoBehaviour
    {
        private const int Port = 27182;
        private const string BridgeVersion = "1.8.0";
        private static readonly JsonSerializerSettings SafeJsonSettings = new JsonSerializerSettings
        {
            ReferenceLoopHandling = ReferenceLoopHandling.Ignore,
            MaxDepth = 16,
            NullValueHandling = NullValueHandling.Ignore
        };

        private sealed class IconRequest
        {
            public string Key;
            public string Kind;
            public string Id;
            public ManualResetEvent Done;
        }

        private TcpListener _listener;
        private Thread _serverThread;
        private volatile bool _running;
        private float _nextSampleTime = 0f;
        private bool _dbBuilt = false;
        private volatile string _lastError = "";
        private string _lastLoggedError = "";

        private readonly object _iconLock = new object();
        private readonly Dictionary<string, byte[]> _iconCache = new Dictionary<string, byte[]>();
        private readonly Dictionary<string, IconRequest> _pendingIcons = new Dictionary<string, IconRequest>();
        private readonly Queue<IconRequest> _iconQueue = new Queue<IconRequest>();

        private volatile byte[] _healthBytes = Encoding.UTF8.GetBytes("{\"ok\":true,\"initializing\":true}");
        private volatile byte[] _stateBytes = Encoding.UTF8.GetBytes("{\"mode\":\"initializing\"}");
        private volatile byte[] _dbBytes = Encoding.UTF8.GetBytes("{\"ready\":false}");

        private void Awake()
        {
            StartHttpServer();
        }

        private void StartHttpServer()
        {
            try
            {
                _listener = new TcpListener(IPAddress.Loopback, Port);
                _listener.Start();
                _running = true;
                _serverThread = new Thread(ServerLoop) { IsBackground = true, Name = "AtsAdvisorHttp" };
                _serverThread.Start();
                BridgeLog.Write("HTTP loopback server listening on 127.0.0.1:" + Port);
            }
            catch (Exception ex)
            {
                BridgeLog.Write("Failed to start HTTP server: " + ex);
            }
        }

        private void ServerLoop()
        {
            while (_running)
            {
                try
                {
                    var client = _listener.AcceptTcpClient();
                    ThreadPool.QueueUserWorkItem(HandleClient, client);
                }
                catch (SocketException)
                {
                    if (!_running) break;
                }
                catch (Exception ex)
                {
                    if (_running) BridgeLog.Write("Accept error: " + ex.Message);
                }
            }
        }

        private void HandleClient(object state)
        {
            using (var client = (TcpClient)state)
            {
                try
                {
                    client.NoDelay = true;
                    client.ReceiveTimeout = 1000;
                    client.SendTimeout = 2000;
                    using (var stream = client.GetStream())
                    using (var reader = new StreamReader(stream, Encoding.ASCII, false, 1024, true))
                    {
                        var reqLine = reader.ReadLine();
                        if (string.IsNullOrEmpty(reqLine)) return;
                        while (true)
                        {
                            var hdr = reader.ReadLine();
                            if (string.IsNullOrEmpty(hdr)) break;
                        }
                        var parts = reqLine.Split(' ');
                        var rawUrl = parts.Length >= 2 ? parts[1] : "/";
                        var path = rawUrl;
                        var query = "";
                        int qIdx = rawUrl.IndexOf('?');
                        if (qIdx >= 0)
                        {
                            path = rawUrl.Substring(0, qIdx);
                            query = rawUrl.Substring(qIdx + 1);
                        }

                        byte[] body;
                        string status = "200 OK";
                        string contentType = "application/json; charset=utf-8";
                        string cacheControl = "no-store";

                        if (path == "/api/health") body = _healthBytes;
                        else if (path == "/api/state") body = _stateBytes;
                        else if (path == "/api/db") body = _dbBytes;
                        else if (path == "/api/icon")
                        {
                            string kind = ParseQueryParam(query, "kind");
                            string itemId = ParseQueryParam(query, "id");
                            byte[] png = GetOrRequestIcon(kind, itemId);
                            if (png != null && png.Length > 0)
                            {
                                body = png;
                                contentType = "image/png";
                                cacheControl = "public, max-age=86400";
                            }
                            else
                            {
                                status = "404 Not Found";
                                body = Encoding.UTF8.GetBytes("{\"error\":\"icon_not_found\"}");
                            }
                        }
                        else
                        {
                            status = "404 Not Found";
                            body = Encoding.UTF8.GetBytes("{\"error\":\"not_found\"}");
                        }

                        var header = "HTTP/1.1 " + status + "\r\n"
                            + "Content-Type: " + contentType + "\r\n"
                            + "Content-Length: " + body.Length + "\r\n"
                            + "Cache-Control: " + cacheControl + "\r\n"
                            + "Access-Control-Allow-Origin: *\r\n"
                            + "Connection: close\r\n\r\n";
                        var hdrBytes = Encoding.ASCII.GetBytes(header);
                        stream.Write(hdrBytes, 0, hdrBytes.Length);
                        stream.Write(body, 0, body.Length);
                        stream.Flush();
                    }
                }
                catch { }
            }
        }

        private static string ParseQueryParam(string query, string key)
        {
            if (string.IsNullOrEmpty(query)) return "";
            var segs = query.Split('&');
            for (int i = 0; i < segs.Length; i++)
            {
                var seg = segs[i];
                int eq = seg.IndexOf('=');
                if (eq <= 0) continue;
                var k = Uri.UnescapeDataString(seg.Substring(0, eq).Replace('+', ' '));
                if (k == key)
                {
                    return Uri.UnescapeDataString(seg.Substring(eq + 1).Replace('+', ' '));
                }
            }
            return "";
        }

        private byte[] GetOrRequestIcon(string kind, string itemId)
        {
            if (string.IsNullOrEmpty(kind) || string.IsNullOrEmpty(itemId) || itemId.Length > 200)
                return null;
            string key = kind + "|" + itemId;
            IconRequest req = null;
            lock (_iconLock)
            {
                byte[] cached;
                if (_iconCache.TryGetValue(key, out cached))
                {
                    return cached;
                }
                if (!_pendingIcons.TryGetValue(key, out req))
                {
                    if (_iconQueue.Count >= 64) return null;
                    req = new IconRequest
                    {
                        Key = key,
                        Kind = kind,
                        Id = itemId,
                        Done = new ManualResetEvent(false)
                    };
                    _pendingIcons[key] = req;
                    _iconQueue.Enqueue(req);
                }
            }

            if (req != null)
            {
                req.Done.WaitOne(1800);
            }

            lock (_iconLock)
            {
                byte[] cached;
                if (_iconCache.TryGetValue(key, out cached))
                {
                    return cached;
                }
            }
            return null;
        }

        private void Update()
        {
            try
            {
                var mainEarly = MainController.Instance;
                if (mainEarly != null)
                {
                    ProcessPendingIcons(mainEarly);
                }
            }
            catch { }

            float now = Time.unscaledTime;
            if (now < _nextSampleTime) return;
            _nextSampleTime = now + 0.5f;

            try
            {
                var main = MainController.Instance;
                if (main == null) return;

                if (!_dbBuilt && main.Settings != null && main.AppServices != null && main.AppServices.Loaded)
                {
                    TryBuildStaticDb(main);
                }

                bool inSettlement = false;
                var gc = GameController.Instance;
                if (gc != null && GameController.IsGameActive && gc.GameServices != null && gc.GameServices.Loaded)
                {
                    inSettlement = true;
                    _lastError = "";
                    _stateBytes = Encoding.UTF8.GetBytes(SerializeSettlement(main, gc.GameServices));
                }
                else
                {
                    _lastError = "";
                    _stateBytes = Encoding.UTF8.GetBytes(SerializeWorldOrMenu(main));
                }

                string ver = "";
                try { ver = main.Build != null ? main.Build.GetVersion() : ""; } catch { }
                string locale = "";
                try { locale = main.AppServices != null && main.AppServices.TextsService != null ? main.AppServices.TextsService.CurrentLocaCode : ""; } catch { }

                var health = new Dictionary<string, object>
                {
                    { "ok", true },
                    { "bridgeVersion", BridgeVersion },
                    { "gameVersion", ver },
                    { "inSettlement", inSettlement },
                    { "locale", locale },
                    { "hasDb", _dbBuilt },
                    { "supportsIcons", true },
                    { "lastError", _lastError },
                    { "timestamp", DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() }
                };
                _healthBytes = Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(health, SafeJsonSettings));
            }
            catch (Exception ex)
            {
                RecordError("Update", ex);
            }
        }

        private static int ResolvePrestigeLevel(DifficultyModel d)
        {
            if (d == null) return 0;
            return d.isAscension ? (d.ascensionIndex + 1) : 0;
        }

        private void RecordError(string scope, Exception ex)
        {
            string msg = scope + ": " + ex.Message;
            _lastError = msg;
            if (msg != _lastLoggedError)
            {
                _lastLoggedError = msg;
                BridgeLog.Write("Error [" + scope + "]: " + ex);
            }
        }

        private string SafeText(LocaText lt)
        {
            try { return lt != null && lt.HasText ? lt.Text : ""; }
            catch { return ""; }
        }

        private string SafeLoca(ITextsService ts, string key)
        {
            try { return ts != null && !string.IsNullOrEmpty(key) && ts.HasKey(key) ? ts.GetLocaText(key) : ""; }
            catch { return ""; }
        }

        private void TryBuildStaticDb(IController main)
        {
            try
            {
                var settings = main.Settings;
                var ts = main.AppServices.TextsService;
                var db = new Dictionary<string, object>();
                db["ready"] = true;
                db["schemaVersion"] = "live-" + (main.Build != null ? main.Build.GetVersion() : "unknown");
                db["locale"] = ts != null ? ts.CurrentLocaCode : "";

                // Races
                var races = new Dictionary<string, object>();
                if (settings.Races != null)
                {
                    foreach (var r in settings.Races)
                    {
                        if (r == null) continue;
                        var needNames = new List<string>();
                        if (r.needs != null) foreach (var n in r.needs) if (n != null) needNames.Add(n.Name);
                        races[r.Name] = new Dictionary<string, object>
                        {
                            { "id", r.Name },
                            { "displayName", SafeText(r.displayName) },
                            { "initialResolve", r.initialResolve },
                            { "minResolve", r.minResolve },
                            { "maxResolve", r.maxResolve },
                            { "minResolveForReputation", (int)r.resolveForReputationTreshold.x },
                            { "maxResolveForReputation", (int)r.resolveForReputationTreshold.y },
                            { "decadence", r.reputationTresholdIncreasePerReputation },
                            { "resolveToReputationRatio", r.resolveToReputationRatio },
                            { "populationToReputationRatio", r.populationToReputationRatio },
                            { "reputationPerSec", r.reputationPerSec },
                            { "maxReputationFromResolvePerSec", r.maxReputationFromResolvePerSec },
                            { "minPopulationToGainReputation", r.minPopulationToGainReputation },
                            { "needsInterval", r.needsInterval },
                            { "hungerTolerance", r.hungerTolerance },
                            { "canBeFavored", r.canBeFavored },
                            { "needs", needNames }
                        };
                    }
                }
                db["races"] = races;

                // Goods
                var goods = new Dictionary<string, object>();
                if (settings.Goods != null)
                {
                    foreach (var g in settings.Goods)
                    {
                        if (g == null) continue;
                        goods[g.Name] = new Dictionary<string, object>
                        {
                            { "id", g.Name },
                            { "displayName", SafeText(g.displayName) },
                            { "category", g.category != null ? g.category.Name : "" },
                            { "eatable", g.eatable },
                            { "eatingFullness", g.eatingFullness },
                            { "canBeBurned", g.canBeBurned },
                            { "burningTime", g.burningTime },
                            { "tradingSellValue", g.tradingSellValue },
                            { "tradingBuyValue", g.tradingBuyValue }
                        };
                    }
                }
                db["goods"] = goods;

                // Needs
                var needs = new Dictionary<string, object>();
                if (settings.Needs != null)
                {
                    foreach (var n in settings.Needs)
                    {
                        if (n == null) continue;
                        needs[n.Name] = new Dictionary<string, object>
                        {
                            { "id", n.Name },
                            { "displayName", n.DisplayName },
                            { "category", n.category != null ? n.category.Name : "" },
                            { "resolveBonus", n.effect != null ? n.effect.resolve : 0 },
                            { "referenceGood", n.referenceGood != null ? n.referenceGood.Name : null },
                            { "requiresInstitution", n.requiresInstitution },
                            { "canBeProhibited", n.canBeProhibited }
                        };
                    }
                }
                db["needs"] = needs;

                // Buildings & recipes
                var buildings = new Dictionary<string, object>();
                if (settings.Buildings != null)
                {
                    foreach (var b in settings.Buildings)
                    {
                        if (b == null) continue;
                        var bDict = new Dictionary<string, object>
                        {
                            { "id", b.Name },
                            { "displayName", SafeText(b.displayName) },
                            { "type", b.Type.ToString() },
                            { "workplaces", b.WorkplacesCount }
                        };
                        var cost = new Dictionary<string, int>();
                        if (b.requiredGoods != null)
                        {
                            foreach (var gr in b.requiredGoods)
                            {
                                if (gr != null && gr.good != null) cost[gr.good.Name] = gr.amount;
                            }
                        }
                        bDict["cost"] = cost;

                        var recList = new List<object>();
                        var wm = b as WorkshopModel;
                        var bpm = b as BlightPostModel;
                        var exm = b as ExtractorModel;
                        var cm = b as CampModel;
                        var gm = b as GathererHutModel;
                        var fhm = b as FishingHutModel;
                        var fm = b as FarmModel;
                        var mm = b as MineModel;
                        var rcm = b as RainCatcherModel;
                        var im = b as InstitutionModel;
                        var hm = b as HouseModel;

                        var wsRecipes = wm != null ? wm.recipes : (bpm != null ? bpm.recipes : null);
                        if (wsRecipes != null)
                        {
                            foreach (var r in wsRecipes)
                            {
                                if (r == null) continue;
                                var slots = new List<object>();
                                if (r.requiredGoods != null)
                                {
                                    foreach (var gs in r.requiredGoods)
                                    {
                                        var alts = new List<object>();
                                        if (gs != null && gs.goods != null)
                                        {
                                            foreach (var gr in gs.goods)
                                            {
                                                if (gr != null && gr.good != null)
                                                    alts.Add(new Dictionary<string, object> { { "good", gr.good.Name }, { "amount", gr.amount } });
                                            }
                                        }
                                        slots.Add(alts);
                                    }
                                }
                                recList.Add(new Dictionary<string, object>
                                {
                                    { "recipeName", r.Name },
                                    { "producedGood", r.producedGood != null && r.producedGood.good != null ? r.producedGood.good.Name : "" },
                                    { "amount", r.producedGood != null ? r.producedGood.amount : 0 },
                                    { "grade", r.grade != null ? r.grade.level : 0 },
                                    { "productionTime", r.productionTime },
                                    { "ingredients", slots }
                                });
                            }
                        }
                        else if (cm != null && cm.recipes != null)
                        {
                            foreach (var r in cm.recipes)
                            {
                                if (r == null || r.refGood == null || r.refGood.good == null) continue;
                                recList.Add(new Dictionary<string, object>
                                {
                                    { "recipeName", r.Name },
                                    { "producedGood", r.refGood.good.Name },
                                    { "amount", r.refGood.amount },
                                    { "grade", r.grade != null ? r.grade.level : 1 },
                                    { "productionTime", r.productionTime },
                                    { "ingredients", new List<object>() }
                                });
                            }
                        }
                        else if (gm != null && gm.recipes != null)
                        {
                            foreach (var r in gm.recipes)
                            {
                                if (r == null || r.refGood == null || r.refGood.good == null) continue;
                                recList.Add(new Dictionary<string, object>
                                {
                                    { "recipeName", r.Name },
                                    { "producedGood", r.refGood.good.Name },
                                    { "amount", r.refGood.amount },
                                    { "grade", r.grade != null ? r.grade.level : 1 },
                                    { "productionTime", r.productionTime },
                                    { "ingredients", new List<object>() }
                                });
                            }
                        }
                        else if (fhm != null && fhm.recipes != null)
                        {
                            foreach (var r in fhm.recipes)
                            {
                                if (r == null || r.refGood == null || r.refGood.good == null) continue;
                                recList.Add(new Dictionary<string, object>
                                {
                                    { "recipeName", r.Name },
                                    { "producedGood", r.refGood.good.Name },
                                    { "amount", r.refGood.amount },
                                    { "grade", r.grade != null ? r.grade.level : 1 },
                                    { "productionTime", r.productionTime },
                                    { "ingredients", new List<object>() }
                                });
                            }
                        }
                        else if (fm != null && fm.recipes != null)
                        {
                            foreach (var r in fm.recipes)
                            {
                                if (r == null || r.producedGood == null || r.producedGood.good == null) continue;
                                recList.Add(new Dictionary<string, object>
                                {
                                    { "recipeName", r.Name },
                                    { "producedGood", r.producedGood.good.Name },
                                    { "amount", r.producedGood.amount },
                                    { "grade", r.grade != null ? r.grade.level : 2 },
                                    { "productionTime", r.plantingTime + r.harvestTime },
                                    { "plantingTime", r.plantingTime },
                                    { "harvestTime", r.harvestTime },
                                    { "ingredients", new List<object>() }
                                });
                            }
                        }
                        else if (mm != null && mm.recipes != null)
                        {
                            foreach (var r in mm.recipes)
                            {
                                if (r == null || r.producedGood == null || r.producedGood.good == null) continue;
                                recList.Add(new Dictionary<string, object>
                                {
                                    { "recipeName", r.Name },
                                    { "producedGood", r.producedGood.good.Name },
                                    { "amount", r.producedGood.amount },
                                    { "grade", r.grade != null ? r.grade.level : 2 },
                                    { "productionTime", r.productionTime },
                                    { "ingredients", new List<object>() }
                                });
                            }
                        }
                        else if (rcm != null && rcm.recipes != null)
                        {
                            foreach (var r in rcm.recipes)
                            {
                                if (r == null || r.water == null) continue;
                                recList.Add(new Dictionary<string, object>
                                {
                                    { "recipeName", r.Name },
                                    { "producedGood", r.GetProducedGood() },
                                    { "amount", r.amount },
                                    { "grade", r.grade != null ? r.grade.level : 1 },
                                    { "productionTime", r.productionTime },
                                    { "ingredients", new List<object>() }
                                });
                            }
                        }
                        else if (exm != null)
                        {
                            bDict["producedAmount"] = exm.producedAmount;
                            bDict["productionTime"] = exm.productionTime;
                            bDict["baseTankCapacity"] = exm.baseTankCapacity;
                        }
                        else if (im != null)
                        {
                            var prov = new List<string>();
                            if (im.recipes != null)
                                foreach (var ir in im.recipes)
                                    if (ir != null && ir.servedNeed != null) prov.Add(ir.servedNeed.Name);
                            bDict["providedNeeds"] = prov;
                        }
                        else if (hm != null)
                        {
                            bDict["houseCapacity"] = hm.housingPlaces;
                            var hr = new List<string>();
                            if (hm.housingRaces != null) foreach (var r in hm.housingRaces) if (r != null) hr.Add(r.Name);
                            bDict["houseRaces"] = hr;
                        }

                        if (recList.Count > 0) bDict["recipes"] = recList;
                        buildings[b.Name] = bDict;
                    }
                }
                db["buildings"] = buildings;

                // Effects
                var effects = new Dictionary<string, object>();
                if (settings.effects != null)
                {
                    foreach (var e in settings.effects)
                    {
                        if (e == null) continue;
                        var ed = new Dictionary<string, object>
                        {
                            { "id", e.Name },
                            { "displayName", e.DisplayName },
                            { "description", e.Description },
                            { "rarity", e.rarity.ToString() },
                            { "isPositive", e.IsPositive },
                            { "tradingBuyValue", e.tradingBuyValue }
                        };
                        PopulateEffectMeta(e, ed);
                        effects[e.Name] = ed;
                    }
                }
                db["effects"] = effects;

                // Biomes
                var biomes = new Dictionary<string, object>();
                if (settings.biomes != null)
                {
                    foreach (var bm in settings.biomes)
                    {
                        if (bm == null) continue;
                        var bdict = SerializeBiomeResources(bm);
                        if (bdict != null) biomes[bm.Name] = bdict;
                    }
                }
                db["biomes"] = biomes;

                // Traders (desiredGoods)
                var traders = new Dictionary<string, object>();
                if (settings.traders != null)
                {
                    foreach (var tm in settings.traders)
                    {
                        if (tm == null) continue;
                        var des = new List<string>();
                        if (tm.desiredGoods != null)
                        {
                            foreach (var dg in tm.desiredGoods)
                            {
                                if (dg != null) AddUnique(des, dg.Name);
                            }
                        }
                        traders[tm.Name] = new Dictionary<string, object>
                        {
                            { "id", tm.Name },
                            { "displayName", tm.displayName != null ? (tm.displayName.Text ?? tm.Name) : tm.Name },
                            { "desiredGoods", des }
                        };
                    }
                }
                db["traders"] = traders;

                // Resource Deposits, Lakes & Ore primary + byproducts
                var deposits = new Dictionary<string, object>();
                if (settings.ResourcesDeposits != null)
                {
                    foreach (var rd in settings.ResourcesDeposits)
                    {
                        if (rd == null) continue;
                        var dObj = SerializeResourceDeposit(rd, "deposit");
                        if (dObj != null) deposits[rd.Name] = dObj;
                    }
                }
                if (settings.Lakes != null)
                {
                    foreach (var lk in settings.Lakes)
                    {
                        if (lk == null) continue;
                        var lObj = SerializeResourceDeposit(lk, "lake");
                        if (lObj != null) deposits[lk.Name] = lObj;
                    }
                }
                if (settings.Ore != null)
                {
                    foreach (var ore in settings.Ore)
                    {
                        if (ore == null) continue;
                        var extras = new List<object>();
                        if (ore.displayExtraProducts != null)
                        {
                            foreach (var ep in ore.displayExtraProducts)
                            {
                                if (ep == null || ep.good == null) continue;
                                extras.Add(new Dictionary<string, object>
                                {
                                    { "good", ep.good.Name },
                                    { "chance", ep.chance },
                                    { "amount", ep.amount }
                                });
                            }
                        }
                        string pGood = "";
                        if (ore.refGood != null && ore.refGood.good != null) pGood = ore.refGood.good.Name;
                        else if (ore.displayProduct != null && ore.displayProduct.good != null) pGood = ore.displayProduct.good.Name;
                        deposits[ore.Name] = new Dictionary<string, object>
                        {
                            { "id", ore.Name },
                            { "kind", "ore" },
                            { "primaryGood", pGood },
                            { "extraGoods", extras }
                        };
                    }
                }
                db["deposits"] = deposits;

                // Difficulties
                var diffs = new Dictionary<string, object>();
                if (settings.difficulties != null)
                {
                    foreach (var d in settings.difficulties)
                    {
                        if (d == null) continue;
                        diffs[d.Name] = new Dictionary<string, object>
                        {
                            { "id", d.Name },
                            { "index", d.index },
                            { "prestige", ResolvePrestigeLevel(d) },
                            { "isAscension", d.isAscension },
                            { "displayName", d.GetRawDisplayName() },
                            { "blightFootprintRate", d.blightFootprintRate },
                            { "blightCorruptionRate", d.blightCorruptionRate }
                        };
                    }
                }
                db["difficulties"] = diffs;

                // Capital Structures & Smoldering City Upgrades
                var capStructs = new Dictionary<string, object>();
                if (settings.capitalStructures != null)
                {
                    foreach (var cs in settings.capitalStructures)
                    {
                        if (cs == null) continue;
                        var uNames = new List<string>();
                        if (cs.upgrades != null)
                        {
                            foreach (var u in cs.upgrades)
                            {
                                if (u != null) uNames.Add(u.Name);
                            }
                        }
                        capStructs[cs.Name] = new Dictionary<string, object>
                        {
                            { "id", cs.Name },
                            { "displayName", SafeText(cs.displayName) },
                            { "upgrades", uNames }
                        };
                    }
                }
                db["capital_structures"] = capStructs;

                var capUpgrades = new Dictionary<string, object>();
                if (settings.capitalUpgrades != null)
                {
                    foreach (var cu in settings.capitalUpgrades)
                    {
                        if (cu == null) continue;
                        var priceDict = new Dictionary<string, int>();
                        if (cu.price != null)
                        {
                            foreach (var pr in cu.price)
                            {
                                if (pr != null && pr.currency != null)
                                    priceDict[pr.currency.Name] = pr.amount;
                            }
                        }
                        var rews = new List<object>();
                        if (cu.rewards != null)
                        {
                            foreach (var rw in cu.rewards)
                            {
                                if (rw == null) continue;
                                var tname = rw.GetType().Name;
                                if (tname.EndsWith("MetaRewardModel"))
                                    tname = tname.Substring(0, tname.Length - "MetaRewardModel".Length);
                                else if (tname.EndsWith("MetaReward"))
                                    tname = tname.Substring(0, tname.Length - "MetaReward".Length);
                                string rDisp = "";
                                string rDesc = "";
                                try { rDisp = rw.DisplayName ?? ""; } catch { }
                                try { rDesc = rw.Description ?? ""; } catch { }
                                rews.Add(new Dictionary<string, object>
                                {
                                    { "type", tname },
                                    { "id", rw.Name },
                                    { "displayName", rDisp },
                                    { "description", rDesc }
                                });
                            }
                        }
                        bool hasAccess = true;
                        try { hasAccess = cu.HasAccessTo(); } catch { }
                        capUpgrades[cu.Name] = new Dictionary<string, object>
                        {
                            { "id", cu.Name },
                            { "required_level", cu.requiredLevel },
                            { "dlc", (int)cu.dlc },
                            { "hasAccess", hasAccess },
                            { "price", priceDict },
                            { "rewards", rews }
                        };
                    }
                }
                db["capital_upgrades"] = capUpgrades;

                _dbBytes = Encoding.UTF8.GetBytes(JsonConvert.SerializeObject(db, SafeJsonSettings));
                _dbBuilt = true;
                BridgeLog.Write("Built live static DB: buildings=" + buildings.Count + " goods=" + goods.Count + " effects=" + effects.Count);
            }
            catch (Exception ex)
            {
                BridgeLog.Write("TryBuildStaticDb error: " + ex);
                _dbBuilt = true; // prevent tight error loop
            }
        }

        private string SerializeWorldOrMenu(IController main)
        {
            var root = new Dictionary<string, object>();
            root["mode"] = "world_or_menu";
            root["bridgeVersion"] = BridgeVersion;
            root["timestamp"] = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            try
            {
                var mc = MetaController.Instance;
                if (mc != null && mc.MetaServices != null && mc.MetaServices.Loaded)
                {
                    var ms = mc.MetaServices.MetaStateService;
                    if (ms != null)
                    {
                        root["embarkBonuses"] = ms.EmbarkBonuses;
                        root["gameConditions"] = ms.GameConditions;
                        root["economy"] = ms.Economy;
                        root["level"] = ms.Level;
                        root["perks"] = ms.Perks;
                        root["capitalState"] = ms.Capital;
                        root["isIronman"] = ms.State != null && ms.State.isIronman;
                        if (ms.Content != null)
                        {
                            root["content"] = new Dictionary<string, object>
                            {
                                { "races", ms.Content.races },
                                { "buildings", ms.Content.buildings }
                            };
                        }
                    }
                    var mps = mc.MetaServices.MetaPerksService;
                    if (mps != null)
                    {
                        try { root["basePreparationPoints"] = mps.GetBasePreparationPoints(); } catch { }
                        try { root["caravansAmount"] = mps.GetCaravansAmount(); } catch { }
                    }
                    var wss = mc.MetaServices.WorldStateService;
                    if (wss != null)
                    {
                        try { root["worldEffects"] = wss.CycleEffects; } catch { }
                    }
                }
            }
            catch { }
            try
            {
                var wc = WorldController.Instance;
                if (wc != null && wc.WorldServices != null && wc.WorldServices.Loaded)
                {
                    var ws = wc.WorldServices;
                    if (ws.WorldEmbarkService != null)
                    {
                        try { root["bonusPreparationPoints"] = ws.WorldEmbarkService.GetBonusPreparationPoints(); } catch { }
                    }
                }
            }
            catch { }
            return JsonConvert.SerializeObject(root, SafeJsonSettings);
        }

        private string SerializeSettlement(IController main, IGameServices gs)
        {
            var root = new Dictionary<string, object>();
            var sectionErrors = new List<string>();
            root["mode"] = "settlement";
            root["bridgeVersion"] = BridgeVersion;
            root["timestamp"] = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();

            var st = gs.StateService;
            var cond = st != null ? st.Conditions : null;
            var gp = st != null ? st.Gameplay : null;
            var obj = st != null ? st.GameObjectives : null;

            // 1. Conditions & Difficulty
            try
            {
                if (cond != null)
                {
                    var diffModel = gs.BiomeService != null ? gs.BiomeService.Difficulty : null;
                    root["conditions"] = new Dictionary<string, object>
                    {
                        { "biomeName", cond.biomeName },
                        { "mapName", cond.mapName },
                        { "difficulty", cond.difficulty },
                        { "prestige", ResolvePrestigeLevel(diffModel) },
                        { "reputationToWin", cond.reputationToWin },
                        { "reputationPenaltyToLoose", cond.reputationPenaltyToLoose },
                        { "reputationPenaltyPerSec", cond.reputationPenaltyPerSec },
                        { "baseDrizzleDuration", cond.baseDrizzleDuration },
                        { "baseClearanceDuration", cond.baseClearanceDuration },
                        { "baseStormDuration", cond.baseStormDuration },
                        { "isBlightActive", cond.isBlightActive },
                        { "blightCorruptionRate", cond.blightCorruptionRate },
                        { "races", cond.races },
                        { "revealedRaces", cond.revealedRaces }
                    };
                }
            }
            catch (Exception ex) { sectionErrors.Add("conditions:" + ex.Message); RecordError("conditions", ex); }

            // 1b. Current Biome Native Resources
            try
            {
                if (gs.BiomeService != null && gs.BiomeService.CurrentBiome != null)
                {
                    var bres = SerializeBiomeResources(gs.BiomeService.CurrentBiome);
                    if (bres != null) root["biomeResources"] = bres;
                }
            }
            catch { }

            // 2. Calendar & Time
            try
            {
                var cal = gs.CalendarService;
                root["calendar"] = new Dictionary<string, object>
                {
                    { "year", cal != null ? cal.Year : (gp != null ? gp.year : 1) },
                    { "season", cal != null ? (int)cal.Season : (gp != null ? (int)gp.season : 0) },
                    { "quarter", cal != null ? (int)cal.Quarter : (gp != null ? (int)gp.quarter : 0) },
                    { "seasonProgress", cal != null ? cal.GetCurrentSeasonProgress() : 0f },
                    { "timeTillNextSeasonChange", cal != null ? cal.GetTimeTillNextSeasonChange() : 0f },
                    { "gameTime", gs.GameTimeService != null ? gs.GameTimeService.Time : 0f },
                    { "timeScale", st != null && st.Engine != null ? st.Engine.timeScale : 1f }
                };
            }
            catch (Exception ex) { sectionErrors.Add("calendar:" + ex.Message); RecordError("calendar", ex); }

            // 3. Objectives
            try
            {
                if (obj != null)
                {
                    var repSvc = gs.ReputationService;
                    float penPerSec = obj.reputationPenaltyRate;
                    try { if (repSvc != null) penPerSec = repSvc.GetReputationPenaltyPerSec(); } catch { }
                    root["objectives"] = new Dictionary<string, object>
                    {
                        { "finished", obj.finished },
                        { "hasWon", obj.hasWon },
                        { "hasLost", obj.hasLost },
                        { "reputation", obj.reputation },
                        { "reputationPenalty", obj.reputationPenalty },
                        { "reputationPenaltyPerSec", penPerSec },
                        { "reputationSources", obj.reputationSources }
                    };
                }
            }
            catch (Exception ex) { sectionErrors.Add("objectives:" + ex.Message); RecordError("objectives", ex); }

            // 4. Hostility (iterate StateService.Hostility.sources safely without GetPointsFor missing-key throws)
            try
            {
                var hostSvc = gs.HostilityService;
                var hState = st != null ? st.Hostility : null;
                if (hState != null)
                {
                    var sources = new Dictionary<string, object>();
                    if (hState.sources != null)
                    {
                        foreach (var kv in hState.sources)
                        {
                            if (kv.Value == null) continue;
                            if (kv.Value.points != 0 || kv.Value.sourceAmount != 0)
                            {
                                sources[kv.Key.ToString()] = new Dictionary<string, object>
                                {
                                    { "points", kv.Value.points },
                                    { "amount", kv.Value.sourceAmount }
                                };
                            }
                        }
                    }
                    int pts = hState.points;
                    int lvl = hState.level;
                    int nextPts = (lvl + 1) * 100;
                    int leftPts = Math.Max(0, nextPts - pts);
                    float mult = 1f;
                    int perWc = 4;
                    int perVil = 2;
                    if (hostSvc != null)
                    {
                        try { if (hostSvc.Points != null) pts = hostSvc.Points.Value; } catch { }
                        try { if (hostSvc.Level != null) lvl = hostSvc.Level.Value; } catch { }
                        try { nextPts = hostSvc.GetPointsForNextLevel(); } catch { }
                        try { leftPts = hostSvc.GetPointsLeftToNextLevel(); } catch { }
                        try { mult = hostSvc.GetMultiplier(); } catch { }
                        try { perWc = hostSvc.GetPointsForEachSource(HostilitySource.Woodcutter); } catch { }
                        try { perVil = hostSvc.GetPointsForEachSource(HostilitySource.Villager); } catch { }
                    }
                    root["hostility"] = new Dictionary<string, object>
                    {
                        { "points", pts },
                        { "level", lvl },
                        { "pointsForNextLevel", nextPts },
                        { "pointsLeftToNextLevel", leftPts },
                        { "multiplier", mult },
                        { "pointsPerWoodcutter", perWc },
                        { "pointsPerVillager", perVil },
                        { "sources", sources }
                    };
                }
            }
            catch (Exception ex) { sectionErrors.Add("hostility:" + ex.Message); RecordError("hostility", ex); }

            // 5. Blightrot
            try
            {
                var bs = gs.BlightService;
                if (bs != null)
                {
                    root["blight"] = new Dictionary<string, object>
                    {
                        { "activeCysts", bs.GetGlobalActiveCysts() },
                        { "freeCysts", bs.CountGlobalFreeCysts() },
                        { "corruptionPerSec", bs.GetGlobalCorruptionPerSec() },
                        { "isCorruptionPredicted", bs.IsCorruptionPredicted() },
                        { "predictedPct", bs.GetPredictedPercentageCorruption() },
                        { "cystsActive", bs.AreCystsActive() }
                    };
                }
            }
            catch (Exception ex) { sectionErrors.Add("blight:" + ex.Message); }

            // 6. Species Resolve & Actors
            try
            {
                var resSvc = gs.ResolveService;
                var vilSvc = gs.VillagersService;
                var needSvc = gs.NeedsService;
                var actors = st != null ? st.Actors : null;
                if (cond != null && cond.races != null)
                {
                    var speciesDict = new Dictionary<string, object>();
                    foreach (var rname in cond.races)
                    {
                        if (string.IsNullOrEmpty(rname)) continue;
                        RaceModel raceModel = null;
                        try { raceModel = main.Settings.GetRace(rname); } catch { }
                        int pop = 0, idle = 0, homeless = 0;
                        try { if (vilSvc != null) pop = vilSvc.GetAliveRaceAmount(rname); } catch { }
                        try { if (vilSvc != null) idle = vilSvc.GetDefaultProfessionAmount(rname); } catch { }
                        try { if (vilSvc != null) homeless = vilSvc.GetHomelessAmount(rname); } catch { }

                        var needsImpact = new Dictionary<string, object>();
                        if (needSvc != null && raceModel != null && raceModel.needs != null)
                        {
                            foreach (var nm in raceModel.needs)
                            {
                                if (nm == null) continue;
                                try
                                {
                                    needsImpact[nm.Name] = new Dictionary<string, object>
                                    {
                                        { "current", needSvc.GetCurrentResolveImpact(raceModel, nm) },
                                        { "max", needSvc.GetMaxResolveImpact(raceModel, nm) },
                                        { "fulfilled", needSvc.CountVillagersWithFulfilled(nm, raceModel) },
                                        { "permitted", needSvc.IsPermited(raceModel, nm) }
                                    };
                                }
                                catch { }
                            }
                        }

                        float curRes = 0f, repGain = 0f, lvProg = 0f, lvLeft = 0f;
                        int rndRes = 0, tgtRes = 0, minRep = 25;
                        bool isLv = false, willLv = false;
                        if (resSvc != null)
                        {
                            try { curRes = resSvc.GetResolveFor(rname); } catch { }
                            try { rndRes = resSvc.GetRoundedResolveFor(rname); } catch { }
                            try { tgtRes = resSvc.GetTargetResolveFor(rname); } catch { }
                            try { minRep = resSvc.GetMinResolveForReputation(rname); } catch { }
                            try { repGain = resSvc.GetReputationGainFor(rname); } catch { }
                            try { lvProg = resSvc.GetLeavingProgress(rname); } catch { }
                            try { lvLeft = resSvc.GetLeavingTimeLeft(rname); } catch { }
                            try { isLv = resSvc.IsRaceLeaving(rname); } catch { }
                            try { willLv = resSvc.WillRaceLeave(rname); } catch { }
                        }

                        speciesDict[rname] = new Dictionary<string, object>
                        {
                            { "population", pop },
                            { "idle", idle },
                            { "homeless", homeless },
                            { "currentResolve", curRes },
                            { "roundedResolve", rndRes },
                            { "targetResolve", tgtRes },
                            { "minResolveForReputation", minRep },
                            { "reputationGain", repGain },
                            { "leavingProgress", lvProg },
                            { "leavingTimeLeft", lvLeft },
                            { "isLeaving", isLv },
                            { "willLeave", willLv },
                            { "canBeFavored", raceModel == null || raceModel.canBeFavored },
                            { "needsImpact", needsImpact }
                        };
                    }
                    root["species"] = speciesDict;
                }
                if (actors != null)
                {
                    root["favoriteRace"] = actors.favoriteRace;
                    root["consumptionPermits"] = actors.consumptionPermits;
                    root["rawFoodConsumptionPermits"] = actors.rawFoodConsumptionPermits;
                    root["globalResolveEffects"] = actors.globalResolveEffects;
                    root["raceResolveEffects"] = actors.raceResolveEffects;
                }
            }
            catch (Exception ex) { sectionErrors.Add("species:" + ex.Message); RecordError("species", ex); }

            // 7. Goods & Storage
            try
            {
                if (st != null && st.GoodsStorage != null && st.GoodsStorage.goods != null && st.GoodsStorage.goods.goods != null)
                {
                    var gmap = new Dictionary<string, int>();
                    foreach (var kv in st.GoodsStorage.goods.goods)
                    {
                        gmap[kv.Key] = kv.Value;
                    }
                    root["goods"] = gmap;
                }
            }
            catch (Exception ex) { sectionErrors.Add("goods:" + ex.Message); RecordError("goods", ex); }

            // 8. Buildings & Content
            try
            {
                if (st != null && st.Buildings != null) root["buildings"] = st.Buildings;
                if (st != null && st.Content != null) root["content"] = st.Content;
                if (st != null && st.Prefs != null) root["prefs"] = st.Prefs;
            }
            catch (Exception ex) { sectionErrors.Add("buildings:" + ex.Message); RecordError("buildings", ex); }

            // 9. Decisions: Blueprints, Cornerstones, Orders, Newcomers, Trade, Seasonal Effects
            try
            {
                if (st != null)
                {
                    root["reputationRewards"] = st.ReputationRewards;
                    try
                    {
                        if (gs.ReputationRewardsService != null && gs.ReputationRewardsService.RewardsToCollect != null)
                            root["rewardsToCollect"] = gs.ReputationRewardsService.RewardsToCollect.Value;
                    }
                    catch { }
                    root["cornerstones"] = st.Cornerstones;
                    try
                    {
                        if (st.Cornerstones != null)
                        {
                            var csDetailMap = new Dictionary<string, object>();
                            if (st.Cornerstones.currentPicks != null)
                            {
                                foreach (var cp in st.Cornerstones.currentPicks)
                                {
                                    if (cp == null || cp.options == null) continue;
                                    foreach (var optId in cp.options)
                                    {
                                        if (string.IsNullOrEmpty(optId) || csDetailMap.ContainsKey(optId)) continue;
                                        try { csDetailMap[optId] = SerializeEffectDetail(main.Settings.GetEffect(optId)); } catch { }
                                    }
                                }
                            }
                            root["cornerstoneDetails"] = csDetailMap;

                            var activeCsDetails = new List<object>();
                            if (st.Cornerstones.activeCornerstones != null)
                            {
                                foreach (var aid in st.Cornerstones.activeCornerstones)
                                {
                                    if (string.IsNullOrEmpty(aid)) continue;
                                    try
                                    {
                                        var det = SerializeEffectDetail(main.Settings.GetEffect(aid));
                                        if (det != null) activeCsDetails.Add(det);
                                    }
                                    catch { }
                                }
                            }
                            root["activeCornerstoneDetails"] = activeCsDetails;
                        }
                        if (gs.CornerstonesService != null)
                        {
                            var csMeta = new Dictionary<string, object>();
                            try
                            {
                                Good payoff = gs.CornerstonesService.GetDeclinePayoff();
                                csMeta["declinePayoffGood"] = payoff.IsNone() ? "" : (payoff.name ?? "");
                                csMeta["declinePayoffAmount"] = payoff.IsNone() ? 0 : payoff.amount;
                            }
                            catch { }
                            try { csMeta["canExtend"] = gs.CornerstonesService.CanExtend(); } catch { }
                            try { csMeta["canAffordExtend"] = gs.CornerstonesService.CanAffordExtend(); } catch { }
                            root["cornerstoneMeta"] = csMeta;
                        }
                    }
                    catch { }

                    root["newcomers"] = st.Newcomers;
                    root["trade"] = st.Trade;
                    try
                    {
                        if (st.Trade != null && st.Trade.visit != null && !string.IsNullOrEmpty(st.Trade.visit.trader) && gs.TradeService != null)
                        {
                            var tm = gs.TradeService.GetTrader(st.Trade.visit);
                            if (tm != null && tm.desiredGoods != null)
                            {
                                var des = new List<string>();
                                foreach (var dg in tm.desiredGoods)
                                {
                                    if (dg != null) AddUnique(des, dg.Name);
                                }
                                root["traderDesiredGoods"] = des;
                            }
                        }
                    }
                    catch { }
                    root["seasonalEffects"] = st.SeasonalEffects;

                    var ordList = new List<object>();
                    if (gs.OrdersService != null && gs.OrdersService.Orders != null)
                    {
                        foreach (var os in gs.OrdersService.Orders)
                        {
                            if (os == null) continue;
                            bool canComp = false;
                            OrderModel om = null;
                            try
                            {
                                if (!string.IsNullOrEmpty(os.model))
                                {
                                    om = main.Settings.GetOrder(os.model);
                                    if (os.picked && !os.isFailed && om != null)
                                        canComp = gs.OrdersService.CanComplete(os, om);
                                }
                            }
                            catch { }

                            var ordObjList = new List<object>();
                            try
                            {
                                if (om != null)
                                {
                                    OrderLogic[] logics = om.GetLogics(os);
                                    if (logics != null)
                                    {
                                        for (int li = 0; li < logics.Length; li++)
                                        {
                                            ObjectiveState ost = (os.objectives != null && li < os.objectives.Length) ? os.objectives[li] : null;
                                            var lo = SerializeOrderLogic(logics[li], ost);
                                            if (lo != null) ordObjList.Add(lo);
                                        }
                                    }
                                }
                            }
                            catch { }

                            var ordRewDetails = new List<object>();
                            try
                            {
                                if (os.rewards != null)
                                {
                                    foreach (var rid in os.rewards)
                                    {
                                        if (string.IsNullOrEmpty(rid)) continue;
                                        try
                                        {
                                            var ed = SerializeEffectDetail(main.Settings.GetEffect(rid));
                                            if (ed != null) ordRewDetails.Add(ed);
                                        }
                                        catch { }
                                    }
                                }
                            }
                            catch { }

                            var resolvedPicks = new List<object>();
                            try
                            {
                                if (os.picks != null)
                                {
                                    foreach (var pk in os.picks)
                                    {
                                        if (pk == null || string.IsNullOrEmpty(pk.model)) continue;
                                        OrderModel pom = null;
                                        try { pom = main.Settings.GetOrder(pk.model); } catch { }
                                        var pkObjs = new List<object>();
                                        try
                                        {
                                            if (pom != null)
                                            {
                                                OrderLogic[] plogics = pom.GetLogics(pk.setIndex);
                                                if (plogics != null)
                                                {
                                                    for (int pli = 0; pli < plogics.Length; pli++)
                                                    {
                                                        var plo = SerializeOrderLogic(plogics[pli], null);
                                                        if (plo != null) pkObjs.Add(plo);
                                                    }
                                                }
                                            }
                                        }
                                        catch { }

                                        var pkRews = new List<object>();
                                        try
                                        {
                                            if (pk.rewards != null)
                                            {
                                                foreach (var rid in pk.rewards)
                                                {
                                                    if (string.IsNullOrEmpty(rid)) continue;
                                                    try
                                                    {
                                                        var ed = SerializeEffectDetail(main.Settings.GetEffect(rid));
                                                        if (ed != null) pkRews.Add(ed);
                                                    }
                                                    catch { }
                                                }
                                            }
                                        }
                                        catch { }

                                        string pkDisp = pk.model;
                                        try
                                        {
                                            if (pom != null && pom.displayName != null && !string.IsNullOrEmpty(pom.displayName.Text))
                                                pkDisp = pom.displayName.Text;
                                        }
                                        catch { }

                                        resolvedPicks.Add(new Dictionary<string, object>
                                        {
                                            { "model", pk.model },
                                            { "setIndex", pk.setIndex },
                                            { "failed", pk.failed },
                                            { "displayName", pkDisp },
                                            { "canBeFailed", pom != null && pom.canBeFailed },
                                            { "timeToFail", pom != null ? pom.timeToFail : 0f },
                                            { "objectives", pkObjs },
                                            { "rewards", pk.rewards },
                                            { "rewardDetails", pkRews }
                                        });
                                    }
                                }
                            }
                            catch { }

                            string ordDisp = os.model ?? "";
                            try
                            {
                                if (om != null && om.displayName != null && !string.IsNullOrEmpty(om.displayName.Text))
                                    ordDisp = om.displayName.Text;
                            }
                            catch { }

                            ordList.Add(new Dictionary<string, object>
                            {
                                { "id", os.id },
                                { "model", os.model },
                                { "tierModel", os.tierModel },
                                { "displayName", ordDisp },
                                { "picked", os.picked },
                                { "seen", os.seen },
                                { "started", os.started },
                                { "completed", os.completed },
                                { "isFailed", os.isFailed },
                                { "shouldBeFailable", os.shouldBeFailable },
                                { "canBeFailed", om != null && om.canBeFailed },
                                { "timeToFail", om != null ? om.timeToFail : 0f },
                                { "timeLeft", os.timeLeft },
                                { "canComplete", canComp },
                                { "objectives", ordObjList },
                                { "rewards", os.rewards },
                                { "rewardDetails", ordRewDetails },
                                { "picks", os.picks },
                                { "resolvedPicks", resolvedPicks }
                            });
                        }
                    }
                    root["orders"] = ordList;
                }
            }
            catch (Exception ex) { sectionErrors.Add("decisions:" + ex.Message); RecordError("decisions", ex); }

            // 10. Discovered Glades ONLY (respecting fog of war)
            try
            {
                if (st != null && st.World != null && st.World.glades != null)
                {
                    var discGlades = new List<object>();
                    int undiscSmall = 0, undiscDangerous = 0, undiscForbidden = 0;
                    foreach (var gl in st.World.glades)
                    {
                        if (gl == null) continue;
                        if (gl.wasDiscovered)
                        {
                            discGlades.Add(new Dictionary<string, object>
                            {
                                { "model", gl.model },
                                { "dangerLevel", (int)gl.dangerLevel },
                                { "deposits", gl.deposits },
                                { "ore", gl.ore },
                                { "lakes", gl.lakes },
                                { "springs", gl.springs },
                                { "relics", gl.relics },
                                { "buildings", gl.buildings }
                            });
                        }
                        else
                        {
                            if (gl.dangerLevel == DangerLevel.None || gl.dangerLevel == DangerLevel.Negative) undiscSmall++;
                            else if (gl.dangerLevel == DangerLevel.Dangerous) undiscDangerous++;
                            else if (gl.dangerLevel == DangerLevel.Forbidden) undiscForbidden++;
                        }
                    }
                    var availDep = new List<string>();
                    if (st.World.resourcesDeposits != null)
                    {
                        foreach (var kv in st.World.resourcesDeposits)
                        {
                            var dep = kv.Value;
                            if (dep != null && dep.isAvailable && dep.isActive && dep.chargesLeft > 0)
                                availDep.Add(dep.model);
                        }
                    }
                    var availLakes = new List<string>();
                    if (st.World.lakes != null)
                    {
                        foreach (var kv in st.World.lakes)
                        {
                            var lk = kv.Value;
                            if (lk != null && lk.isAvailable && lk.hasAnyCharges && lk.chargesLeft > 0)
                                availLakes.Add(lk.model);
                        }
                    }
                    if (availDep.Count > 0 || availLakes.Count > 0)
                    {
                        discGlades.Add(new Dictionary<string, object>
                        {
                            { "model", "Available Field Resources" },
                            { "dangerLevel", 0 },
                            { "deposits", availDep },
                            { "ore", new List<string>() },
                            { "lakes", availLakes },
                            { "springs", new List<string>() },
                            { "relics", new List<object>() }
                        });
                    }
                    root["glades"] = new Dictionary<string, object>
                    {
                        { "discovered", discGlades },
                        { "undiscoveredCounts", new Dictionary<string, int> { { "small", undiscSmall }, { "dangerous", undiscDangerous }, { "forbidden", undiscForbidden } } }
                    };
                }
            }
            catch (Exception ex) { sectionErrors.Add("glades:" + ex.Message); RecordError("glades", ex); }

            // 11. Live Glade Events / Relics (Fair-Play: only seen & unresolved)
            try
            {
                var bs = gs.BuildingsService;
                if (bs != null && bs.Relics != null)
                {
                    float gTime = gs.GameTimeService != null ? gs.GameTimeService.Time : 0f;
                    var liveRelics = new List<object>();
                    foreach (var kv in bs.Relics)
                    {
                        var rel = kv.Value;
                        if (rel == null || rel.state == null || rel.model == null) continue;
                        if (!rel.state.seen || rel.state.investigationFinished) continue;

                        int assignedW = 0;
                        if (rel.state.workers != null)
                        {
                            for (int wi = 0; wi < rel.state.workers.Length; wi++)
                            {
                                if (rel.state.workers[wi] > 0) assignedW++;
                            }
                        }
                        int maxW = rel.Workplaces != null && rel.Workplaces.Length > 0 ? rel.Workplaces.Length : 2;
                        float nextEffLeft = -1f;
                        bool hasDyn = rel.model.hasDynamicEffects;
                        try
                        {
                            if (hasDyn && !rel.IsLastDynamicEffectReached())
                            {
                                float val = rel.state.nextDynamicEffectChange;
                                float iv = rel.GetNextDynamicEffectsInterval();
                                if (val > gTime) nextEffLeft = val - gTime;
                                else if (val > 0f && val <= iv + 2f) nextEffLeft = val;
                                else nextEffLeft = 0f;
                            }
                        }
                        catch { }

                        var threatEffects = new List<object>();
                        try
                        {
                            if (rel.model.effectsTiers != null && rel.model.effectsTiers.Length > 0)
                            {
                                int curIdx = rel.state.currentDynamicEffect;
                                int targetTier = curIdx + 1;
                                if (targetTier < 0) targetTier = 0;
                                if (targetTier < rel.model.effectsTiers.Length && rel.model.effectsTiers[targetTier] != null)
                                {
                                    var step = rel.model.effectsTiers[targetTier];
                                    if (step.effect != null)
                                    {
                                        for (int ei = 0; ei < step.effect.Length; ei++)
                                        {
                                            var ed = SerializeEffectDetail(step.effect[ei]);
                                            if (ed != null) threatEffects.Add(ed);
                                        }
                                    }
                                }
                            }
                        }
                        catch { }

                        var decList = new List<object>();
                        try
                        {
                            var diff = rel.Difficulty;
                            if (diff != null && diff.decisions != null)
                            {
                                for (int di = 0; di < diff.decisions.Length; di++)
                                {
                                    var dec = diff.decisions[di];
                                    if (dec == null) continue;
                                    string dLabel = "";
                                    try { dLabel = rel.GetDecisionLabel(di); } catch { }

                                    var reqGoods = new List<object>();
                                    try
                                    {
                                        var rSets = dec.RequriedGoods;
                                        if (rSets != null)
                                        {
                                            for (int si = 0; si < rSets.Length; si++)
                                            {
                                                var gset = rSets[si];
                                                if (gset == null || gset.goods == null) continue;
                                                var alts = new List<object>();
                                                for (int gi = 0; gi < gset.goods.Length; gi++)
                                                {
                                                    var gref = gset.goods[gi];
                                                    if (gref == null || gref.good == null) continue;
                                                    alts.Add(new Dictionary<string, object>
                                                    {
                                                        { "good", gref.good.Name },
                                                        { "amount", gref.amount }
                                                    });
                                                }
                                                if (alts.Count > 0) reqGoods.Add(alts);
                                            }
                                        }
                                    }
                                    catch { }

                                    var workEffs = new List<object>();
                                    try
                                    {
                                        if (dec.workingEffects != null)
                                        {
                                            for (int wi = 0; wi < dec.workingEffects.Length; wi++)
                                            {
                                                var ed = SerializeEffectDetail(dec.workingEffects[wi]);
                                                if (ed != null) workEffs.Add(ed);
                                            }
                                        }
                                    }
                                    catch { }

                                    var rewEffs = new List<object>();
                                    try
                                    {
                                        if (rel.model.decisionsRewards != null && di < rel.model.decisionsRewards.Length && rel.model.decisionsRewards[di] != null)
                                        {
                                            var allEffs = rel.model.decisionsRewards[di].GetAllEffects();
                                            if (allEffs != null)
                                            {
                                                foreach (var reff in allEffs)
                                                {
                                                    var ed = SerializeEffectDetail(reff);
                                                    if (ed != null) rewEffs.Add(ed);
                                                }
                                            }
                                        }
                                    }
                                    catch { }

                                    decList.Add(new Dictionary<string, object>
                                    {
                                        { "index", di },
                                        { "label", dLabel },
                                        { "workingTime", dec.workingTime },
                                        { "requiredGoods", reqGoods },
                                        { "workingEffects", workEffs },
                                        { "rewards", rewEffs }
                                    });
                                }
                            }
                        }
                        catch { }

                        float fullWt = 0f, expLeft = 0f, wtMax = 0f;
                        bool allDeliv = true;
                        try { fullWt = rel.GetFullWorkTime(); } catch { }
                        try { expLeft = rel.GetExpectedWorkingTimeLeft(); } catch { }
                        try { wtMax = rel.GetWorkTimeWith(maxW); } catch { }
                        try { allDeliv = rel.AllRelicGoodsDelivered(); } catch { }

                        liveRelics.Add(new Dictionary<string, object>
                        {
                            { "id", rel.state.id },
                            { "model", rel.state.model },
                            { "displayName", rel.DisplayName },
                            { "dangerLevel", (int)rel.model.dangerLevel },
                            { "isDangerous", rel.model.IsDangerous },
                            { "isNegative", rel.model.IsNegative },
                            { "isContinuous", rel.AreEffectsContinuous() },
                            { "areEffectsPermanent", rel.model.areEffectsPermanent },
                            { "hasDynamicEffects", hasDyn },
                            { "investigationStarted", rel.state.investigationStarted },
                            { "investigationFinished", rel.state.investigationFinished },
                            { "workProgress", rel.state.workProgress },
                            { "decisionIndex", rel.state.decisionIndex },
                            { "assignedWorkers", assignedW },
                            { "maxWorkers", maxW },
                            { "allGoodsDelivered", allDeliv },
                            { "fullWorkTime", fullWt },
                            { "expectedWorkTimeLeft", expLeft },
                            { "workTimeMaxWorkers", wtMax },
                            { "nextEffectTimeLeft", nextEffLeft },
                            { "currentDynamicEffect", rel.state.currentDynamicEffect },
                            { "threatEffects", threatEffects },
                            { "decisions", decList }
                        });
                    }
                    root["liveRelics"] = liveRelics;
                }
            }
            catch (Exception ex) { sectionErrors.Add("liveRelics:" + ex.Message); RecordError("liveRelics", ex); }

            // 12. Sealed Forest Continuous 4-Stage Quest Chain & Plagues
            try
            {
                var sealSvc = gs.GameSealService;
                bool isSealedBiome = sealSvc != null && sealSvc.IsSealedBiome();
                if (!isSealedBiome && cond != null && !string.IsNullOrEmpty(cond.biomeName) && cond.biomeName.IndexOf("Sealed", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    isSealedBiome = true;
                }
                if (isSealedBiome)
                {
                    bool isSealComp = false;
                    try { if (sealSvc != null) isSealComp = sealSvc.IsSealCompleted(); } catch { }

                    object curPlagueObj = null;
                    object nextPlagueObj = null;
                    if (st != null && st.SealGame != null)
                    {
                        if (!string.IsNullOrEmpty(st.SealGame.currentEffect))
                        {
                            try { curPlagueObj = SerializeEffectDetail(main.Settings.GetEffect(st.SealGame.currentEffect)); } catch { }
                        }
                        if (!string.IsNullOrEmpty(st.SealGame.nextEffect))
                        {
                            try { nextPlagueObj = SerializeEffectDetail(main.Settings.GetEffect(st.SealGame.nextEffect)); } catch { }
                        }
                    }

                    bool sealFound = false;
                    var stagesList = new List<object>();
                    int activeStageIdx = 0;
                    int completedStages = 0;

                    var bs = gs.BuildingsService;
                    if (bs != null && bs.Seals != null)
                    {
                        foreach (var kv in bs.Seals)
                        {
                            var seal = kv.Value;
                            if (seal == null || seal.state == null || seal.model == null) continue;

                            try { if (seal.CanBePicked()) sealFound = true; } catch { }
                            if (!sealFound && st != null && st.World != null && st.World.glades != null)
                            {
                                foreach (var gl in st.World.glades)
                                {
                                    if (gl != null && gl.wasDiscovered && gl.fields != null && gl.fields.Contains(seal.state.field))
                                    {
                                        sealFound = true;
                                        break;
                                    }
                                }
                            }

                            var kits = seal.state.kits;
                            var kModels = seal.model.kitsLevels;
                            if (kits != null)
                            {
                                for (int ki = 0; ki < kits.Length; ki++)
                                {
                                    var kState = kits[ki];
                                    var kModel = (kModels != null && ki < kModels.Length) ? kModels[ki] : null;
                                    bool kComp = kState != null && kState.completedIndex >= 0;
                                    if (kComp) completedStages++;

                                    var optsList = new List<object>();
                                    if (kState != null && kState.orders != null)
                                    {
                                        for (int pi = 0; pi < kState.orders.Length; pi++)
                                        {
                                            var os = kState.orders[pi];
                                            var pm = (kModel != null && kModel.parts != null && pi < kModel.parts.Length) ? kModel.parts[pi] : null;
                                            OrderModel om = null;
                                            if (os != null && !string.IsNullOrEmpty(os.model))
                                            {
                                                try { om = main.Settings.GetOrder(os.model); } catch { }
                                            }
                                            if (om == null && pm != null) om = pm.order;

                                            bool canComp = false;
                                            try
                                            {
                                                if (gs.OrdersService != null && os != null && om != null && !os.completed)
                                                    canComp = gs.OrdersService.CanComplete(os, om);
                                            }
                                            catch { }

                                            var objList = new List<object>();
                                            try
                                            {
                                                if (om != null && os != null && os.objectives != null)
                                                {
                                                    var logics = om.GetLogics(os);
                                                    if (logics != null)
                                                    {
                                                        for (int li = 0; li < logics.Length && li < os.objectives.Length; li++)
                                                        {
                                                            var lg = logics[li];
                                                            var ost = os.objectives[li];
                                                            if (lg == null || ost == null) continue;
                                                            objList.Add(new Dictionary<string, object>
                                                            {
                                                                { "type", lg.Type.ToString() },
                                                                { "text", lg.GetObjectiveText(ost) },
                                                                { "amountText", lg.GetAmountText(ost) },
                                                                { "completed", lg.IsCompleted(ost) }
                                                            });
                                                        }
                                                    }
                                                }
                                            }
                                            catch { }

                                            optsList.Add(new Dictionary<string, object>
                                            {
                                                { "partIndex", pi },
                                                { "name", pm != null ? SafeText(pm.displayName) : "" },
                                                { "description", pm != null ? SafeText(pm.description) : "" },
                                                { "orderModel", os != null ? os.model : (om != null ? om.Name : "") },
                                                { "completed", os != null && os.completed },
                                                { "canComplete", canComp },
                                                { "objectives", objList }
                                            });
                                        }
                                    }

                                    object stageRew = null;
                                    try
                                    {
                                        if (kModel != null && kModel.reward != null)
                                            stageRew = SerializeEffectDetail(kModel.reward);
                                    }
                                    catch { }

                                    stagesList.Add(new Dictionary<string, object>
                                    {
                                        { "stageIndex", ki },
                                        { "completed", kComp },
                                        { "completedPartIndex", kState != null ? kState.completedIndex : -1 },
                                        { "reward", stageRew },
                                        { "options", optsList }
                                    });
                                }
                                activeStageIdx = completedStages < kits.Length ? completedStages : Math.Max(0, kits.Length - 1);
                            }
                            break;
                        }
                    }

                    root["seal"] = new Dictionary<string, object>
                    {
                        { "isSealedBiome", true },
                        { "isSealCompleted", isSealComp },
                        { "sealFound", sealFound },
                        { "activeStageIndex", activeStageIdx },
                        { "totalStages", stagesList.Count > 0 ? stagesList.Count : 4 },
                        { "completedStages", completedStages },
                        { "currentPlague", curPlagueObj },
                        { "nextPlague", nextPlagueObj },
                        { "stages", stagesList }
                    };
                }
            }
            catch (Exception ex) { sectionErrors.Add("seal:" + ex.Message); RecordError("seal", ex); }

            if (sectionErrors.Count > 0)
            {
                root["sectionErrors"] = sectionErrors;
            }
            try
            {
                var mc = MetaController.Instance;
                if (mc != null && mc.MetaServices != null && mc.MetaServices.Loaded)
                {
                    var ms = mc.MetaServices.MetaStateService;
                    if (ms != null)
                    {
                        var metaObj = new Dictionary<string, object>();
                        metaObj["level"] = ms.Level;
                        metaObj["economy"] = ms.Economy;
                        metaObj["capitalState"] = ms.Capital;
                        metaObj["perks"] = ms.Perks;
                        metaObj["isIronman"] = ms.State != null && ms.State.isIronman;
                        if (ms.Content != null)
                        {
                            metaObj["content"] = new Dictionary<string, object>
                            {
                                { "races", ms.Content.races },
                                { "buildings", ms.Content.buildings }
                            };
                        }
                        root["meta"] = metaObj;
                    }
                }
            }
            catch { }
            return JsonConvert.SerializeObject(root, SafeJsonSettings);
        }

        private static Dictionary<string, object> SerializeEffectDetail(EffectModel em)
        {
            if (em == null) return null;
            var d = new Dictionary<string, object>
            {
                { "id", em.Name },
                { "displayName", em.DisplayName },
                { "description", em.Description },
                { "isPositive", em.IsPositive },
                { "rarity", em.rarity.ToString() },
                { "tradingBuyValue", em.tradingBuyValue }
            };
            var gr = em as GlobalResolveEffectEffectModel;
            if (gr != null && gr.effect != null)
            {
                d["resolveDelta"] = gr.effect.resolve;
            }
            var rr = em as RaceResolveEffectEffectModel;
            if (rr != null && rr.effect != null)
            {
                d["raceResolveDelta"] = rr.effect.resolve;
                d["targetRace"] = rr.race != null ? rr.race.Name : "";
            }
            var hm = em as HostilityEffectModel;
            if (hm != null)
            {
                d["hostilityDelta"] = hm.amount;
            }
            var bm = em as EnginesBlightRateEffectModel;
            if (bm != null)
            {
                d["blightRateDelta"] = bm.amount;
            }
            PopulateEffectMeta(em, d);
            return d;
        }

        private static void PopulateEffectMeta(EffectModel em, Dictionary<string, object> d)
        {
            if (em == null || d == null) return;
            try
            {
                d["effectType"] = em.GetType().Name;
                var targetGoods = new List<string>();
                var targetBuildings = new List<string>();
                var targetProfessions = new List<string>();
                string role = "";
                CollectEffectMeta(em, targetGoods, targetBuildings, targetProfessions, ref role, 0);
                if (!string.IsNullOrEmpty(role)) d["effectRole"] = role;
                if (targetGoods.Count > 0) d["targetGoods"] = targetGoods;
                if (targetBuildings.Count > 0) d["targetBuildings"] = targetBuildings;
                if (targetProfessions.Count > 0) d["targetProfessions"] = targetProfessions;
            }
            catch { }
        }

        private static void AddUnique(List<string> list, string val)
        {
            if (!string.IsNullOrEmpty(val) && !list.Contains(val)) list.Add(val);
        }

        private static void CollectEffectMeta(
            EffectModel em,
            List<string> targetGoods,
            List<string> targetBuildings,
            List<string> targetProfessions,
            ref string role,
            int depth)
        {
            if (em == null || depth > 2) return;

            var grp = em as GoodsRawProductionEffectModel;
            if (grp != null)
            {
                if (string.IsNullOrEmpty(role)) role = "raw_prod_bonus";
                if (grp.good != null && grp.good.good != null) AddUnique(targetGoods, grp.good.good.Name);
                return;
            }
            var gpm = em as GoodsPerMinEffectModel;
            if (gpm != null)
            {
                if (string.IsNullOrEmpty(role)) role = "per_min_grant";
                if (gpm.good != null && gpm.good.good != null) AddUnique(targetGoods, gpm.good.good.Name);
                return;
            }
            var ge = em as GoodsEffectModel;
            if (ge != null)
            {
                if (string.IsNullOrEmpty(role)) role = "instant_grant";
                if (ge.good != null && ge.good.good != null) AddUnique(targetGoods, ge.good.good.Name);
                return;
            }
            var pre = em as ProductionRateEffectModel;
            if (pre != null)
            {
                if (string.IsNullOrEmpty(role)) role = "building_speed";
                if (pre.building != null) AddUnique(targetBuildings, pre.building.Name);
                return;
            }
            var bpe = em as BuildingProductionEffectModel;
            if (bpe != null)
            {
                if (string.IsNullOrEmpty(role)) role = "building_prod";
                if (bpe.building != null) AddUnique(targetBuildings, bpe.building.Name);
                return;
            }
            var bbe = em as BuildingEffectModel;
            if (bbe != null)
            {
                if (string.IsNullOrEmpty(role)) role = "building_blueprint";
                if (bbe.building != null) AddUnique(targetBuildings, bbe.building.Name);
                return;
            }
            var pse = em as ProfessionSpeedEffectModel;
            if (pse != null)
            {
                if (string.IsNullOrEmpty(role)) role = "profession_speed";
                if (pse.profession != null) AddUnique(targetProfessions, pse.profession.Name);
                return;
            }
            if (em is HarvestingRateEffectModel || em is PlantingRateEffectModel)
            {
                if (string.IsNullOrEmpty(role)) role = "farm_speed";
                return;
            }
            if (em is GlobalProductionRateEffectModel)
            {
                if (string.IsNullOrEmpty(role)) role = "global_speed";
                return;
            }
            var ce = em as CompositeEffectModel;
            if (ce != null && ce.rewards != null)
            {
                for (int i = 0; i < ce.rewards.Length; i++)
                {
                    CollectEffectMeta(ce.rewards[i], targetGoods, targetBuildings, targetProfessions, ref role, depth + 1);
                }
            }
        }

        private static Dictionary<string, object> SerializeResourceDeposit(ResourceModel rm, string kind)
        {
            if (rm == null) return null;
            string pGood = (rm.production != null && rm.production.good != null) ? rm.production.good.Name : "";
            var extras = new List<object>();
            if (rm.extraProduction != null)
            {
                foreach (var ep in rm.extraProduction)
                {
                    if (ep == null || ep.good == null) continue;
                    extras.Add(new Dictionary<string, object>
                    {
                        { "good", ep.good.Name },
                        { "chance", ep.chance },
                        { "amount", ep.amount }
                    });
                }
            }
            int minGrade = (rm.type == ResourceSize.Small) ? 1 : 2;
            try
            {
                if (rm.minGradeToCollect != null) minGrade = rm.minGradeToCollect.level;
            }
            catch { }
            return new Dictionary<string, object>
            {
                { "id", rm.Name },
                { "kind", kind },
                { "primaryGood", pGood },
                { "extraGoods", extras },
                { "resourceSize", rm.type.ToString() },
                { "minGrade", minGrade },
                { "charges", rm.charges }
            };
        }

        private static Dictionary<string, object> SerializeBiomeResources(BiomeModel bm)
        {
            if (bm == null) return null;
            var treeGoods = new List<string>();
            var depositGoods = new List<string>();
            var depositExtraGoods = new List<string>();
            var oreGoods = new List<string>();

            try
            {
                var tg = bm.GetTreesGoods();
                if (tg != null)
                {
                    foreach (var g in tg) if (g != null) AddUnique(treeGoods, g.Name);
                }
            }
            catch { }

            try
            {
                if (bm.mapResources != null && bm.mapResources.resourcesRules != null)
                {
                    foreach (var rr in bm.mapResources.resourcesRules)
                    {
                        if (rr == null || rr.resource == null) continue;
                        if (rr.resource.production != null && rr.resource.production.good != null)
                            AddUnique(treeGoods, rr.resource.production.good.Name);
                        if (rr.resource.extraProduction != null)
                        {
                            foreach (var ep in rr.resource.extraProduction)
                            {
                                if (ep != null && ep.good != null) AddUnique(treeGoods, ep.good.Name);
                            }
                        }
                    }
                }
            }
            catch { }

            try
            {
                var dg = bm.GetDepositsGoods();
                if (dg != null)
                {
                    foreach (var g in dg) if (g != null) AddUnique(depositGoods, g.Name);
                }
            }
            catch { }

            try
            {
                if (bm.gladesDeposits != null && bm.gladesDeposits.levels != null)
                {
                    foreach (var lvl in bm.gladesDeposits.levels)
                    {
                        if (lvl == null || lvl.chances == null) continue;
                        foreach (var ch in lvl.chances)
                        {
                            if (ch == null || ch.deposit == null) continue;
                            if (ch.deposit.production != null && ch.deposit.production.good != null)
                                AddUnique(depositGoods, ch.deposit.production.good.Name);
                            if (ch.deposit.extraProduction != null)
                            {
                                foreach (var ep in ch.deposit.extraProduction)
                                {
                                    if (ep != null && ep.good != null) AddUnique(depositExtraGoods, ep.good.Name);
                                }
                            }
                        }
                    }
                }
            }
            catch { }

            try
            {
                if (bm.oreDeposits != null && bm.oreDeposits.levels != null)
                {
                    foreach (var lvl in bm.oreDeposits.levels)
                    {
                        if (lvl == null || lvl.chances == null) continue;
                        foreach (var ch in lvl.chances)
                        {
                            if (ch == null || ch.ore == null) continue;
                            if (ch.ore.refGood != null && ch.ore.refGood.good != null)
                                AddUnique(oreGoods, ch.ore.refGood.good.Name);
                            if (ch.ore.displayProduct != null && ch.ore.displayProduct.good != null)
                                AddUnique(oreGoods, ch.ore.displayProduct.good.Name);
                            if (ch.ore.displayExtraProducts != null)
                            {
                                foreach (var ep in ch.ore.displayExtraProducts)
                                {
                                    if (ep != null && ep.good != null)
                                    {
                                        AddUnique(oreGoods, ep.good.Name);
                                        AddUnique(depositExtraGoods, ep.good.Name);
                                    }
                                }
                            }
                        }
                    }
                }
            }
            catch { }

            bool hasSoil = false;
            try
            {
                hasSoil = bm.landPatches != null && bm.landPatches.patchTiers != null && bm.landPatches.patchTiers.Length > 0;
            }
            catch { }

            string soilGrade = "";
            try
            {
                if (bm.soilGrade != null) soilGrade = bm.soilGrade.Text ?? "";
            }
            catch { }

            return new Dictionary<string, object>
            {
                { "id", bm.Name },
                { "displayName", bm.displayName != null ? (bm.displayName.Text ?? bm.Name) : bm.Name },
                { "treeGoods", treeGoods },
                { "depositGoods", depositGoods },
                { "depositExtraGoods", depositExtraGoods },
                { "oreGoods", oreGoods },
                { "hasFertileSoil", hasSoil },
                { "soilGrade", soilGrade }
            };
        }

        private static Dictionary<string, object> SerializeOrderLogic(OrderLogic lg, ObjectiveState ost)
        {
            if (lg == null) return null;
            var d = new Dictionary<string, object>();
            try { d["type"] = lg.Type.ToString(); } catch { d["type"] = "None"; }
            try { d["timed"] = lg.Timed; } catch { d["timed"] = false; }
            try { d["displayName"] = lg.DisplayName ?? ""; } catch { }
            try { d["description"] = lg.Description ?? ""; } catch { }
            try { d["amountText"] = ost != null ? (lg.GetAmountText(ost) ?? "") : (lg.GetAmountText() ?? ""); } catch { d["amountText"] = ""; }
            try { d["objectiveText"] = ost != null ? (lg.GetObjectiveText(ost) ?? "") : ""; } catch { d["objectiveText"] = ""; }
            try { d["completed"] = ost != null && lg.IsCompleted(ost); } catch { d["completed"] = false; }
            try { d["currentAmount"] = ost != null ? ost.amount : (lg.HasStoredAmount ? lg.GetStoredAmount : 0); } catch { d["currentAmount"] = 0; }
            try
            {
                var gl = lg as GoodLogic;
                if (gl != null && gl.goodRef != null)
                {
                    d["goodName"] = gl.goodRef.good != null ? gl.goodRef.good.Name : (gl.goodRef.Name ?? "");
                    d["goodAmount"] = gl.goodRef.amount;
                }
            }
            catch { }
            return d;
        }

        private void ProcessPendingIcons(IController main)
        {
            if (main == null || main.Settings == null) return;
            int budget = 6;
            while (budget > 0)
            {
                IconRequest req = null;
                lock (_iconLock)
                {
                    if (_iconQueue.Count == 0) break;
                    req = _iconQueue.Dequeue();
                }
                budget--;
                if (req == null) continue;

                byte[] result = new byte[0];
                try
                {
                    Sprite sp = LookupSprite(main, req.Kind, req.Id);
                    if (sp != null)
                    {
                        int maxDim = req.Kind == "race_wide" ? 256 : 128;
                        byte[] encoded = EncodeSpriteToPng(sp, maxDim);
                        if (encoded != null && encoded.Length > 0)
                        {
                            result = encoded;
                        }
                    }
                }
                catch { }
                finally
                {
                    lock (_iconLock)
                    {
                        if (_iconCache.Count >= 512)
                        {
                            _iconCache.Clear();
                        }
                        _iconCache[req.Key] = result;
                        _pendingIcons.Remove(req.Key);
                    }
                    try { req.Done.Set(); } catch { }
                }
            }
        }

        private static Sprite LookupSprite(IController main, string kind, string id)
        {
            var s = main.Settings;
            if (s == null || string.IsNullOrEmpty(id)) return null;
            try
            {
                if (kind == "race")
                {
                    var rm = s.GetRace(id);
                    return rm != null ? (rm.icon != null ? rm.icon : rm.roundIcon) : null;
                }
                if (kind == "race_round")
                {
                    var rm = s.GetRace(id);
                    return rm != null ? (rm.roundIcon != null ? rm.roundIcon : rm.icon) : null;
                }
                if (kind == "race_wide")
                {
                    var rm = s.GetRace(id);
                    return rm != null ? (rm.widePortrait != null ? rm.widePortrait : rm.icon) : null;
                }
                if (kind == "good")
                {
                    var sp = s.GetGoodIcon(id);
                    if (sp != null) return sp;
                    var gm = s.GetGood(id);
                    return gm != null ? gm.icon : null;
                }
                if (kind == "building")
                {
                    var bm = s.GetBuilding(id);
                    return bm != null ? bm.icon : null;
                }
                if (kind == "biome")
                {
                    var biom = s.GetBiome(id);
                    return biom != null ? biom.icon : null;
                }
                if (kind == "effect")
                {
                    var em = s.GetEffect(id);
                    return em != null ? em.GetIcon() : null;
                }
                if (kind == "order")
                {
                    var om = s.GetOrder(id);
                    return om != null ? om.GetIcon() : null;
                }
                if (kind == "trader")
                {
                    var tm = s.GetTrader(id);
                    return tm != null ? tm.icon : null;
                }
            }
            catch { }
            return null;
        }

        private static byte[] EncodeSpriteToPng(Sprite sprite, int maxDim)
        {
            if (sprite == null) return null;
            Texture2D tex = sprite.texture;
            if (tex == null || tex.width <= 0 || tex.height <= 0) return null;

            float minU = 0f, minV = 0f, maxU = 1f, maxV = 1f;
            int srcW = tex.width;
            int srcH = tex.height;
            bool gotUv = false;

            try
            {
                Rect tr = sprite.textureRect;
                if (tr.width > 1f && tr.height > 1f)
                {
                    minU = tr.x / tex.width;
                    minV = tr.y / tex.height;
                    maxU = (tr.x + tr.width) / tex.width;
                    maxV = (tr.y + tr.height) / tex.height;
                    srcW = Mathf.RoundToInt(tr.width);
                    srcH = Mathf.RoundToInt(tr.height);
                    gotUv = true;
                }
            }
            catch { }

            if (!gotUv)
            {
                try
                {
                    Vector2[] uvs = sprite.uv;
                    if (uvs != null && uvs.Length > 0)
                    {
                        minU = 1f; minV = 1f; maxU = 0f; maxV = 0f;
                        for (int i = 0; i < uvs.Length; i++)
                        {
                            if (uvs[i].x < minU) minU = uvs[i].x;
                            if (uvs[i].y < minV) minV = uvs[i].y;
                            if (uvs[i].x > maxU) maxU = uvs[i].x;
                            if (uvs[i].y > maxV) maxV = uvs[i].y;
                        }
                        srcW = Mathf.Max(16, Mathf.RoundToInt((maxU - minU) * tex.width));
                        srcH = Mathf.Max(16, Mathf.RoundToInt((maxV - minV) * tex.height));
                    }
                }
                catch { }
            }

            float scale = Mathf.Min(1f, (float)maxDim / (float)Mathf.Max(srcW, srcH));
            int outW = Mathf.Max(16, Mathf.RoundToInt(srcW * scale));
            int outH = Mathf.Max(16, Mathf.RoundToInt(srcH * scale));

            RenderTexture prevRt = RenderTexture.active;
            RenderTexture rt = null;
            Texture2D dst = null;
            try
            {
                rt = RenderTexture.GetTemporary(outW, outH, 0, RenderTextureFormat.ARGB32, RenderTextureReadWrite.Default);
                RenderTexture.active = rt;
                GL.Clear(true, true, new Color(0f, 0f, 0f, 0f));
                Graphics.Blit(tex, rt, new Vector2(maxU - minU, maxV - minV), new Vector2(minU, minV));

                dst = new Texture2D(outW, outH, TextureFormat.RGBA32, false);
                dst.ReadPixels(new Rect(0f, 0f, outW, outH), 0, 0);
                dst.Apply();
                return ImageConversion.EncodeToPNG(dst);
            }
            catch
            {
                return null;
            }
            finally
            {
                RenderTexture.active = prevRt;
                if (rt != null) RenderTexture.ReleaseTemporary(rt);
                if (dst != null) UnityEngine.Object.Destroy(dst);
            }
        }

        private void OnApplicationQuit()
        {
            Shutdown();
        }

        private void OnDestroy()
        {
            Shutdown();
        }

        private void Shutdown()
        {
            _running = false;
            try { if (_listener != null) _listener.Stop(); } catch { }
        }
    }
}
