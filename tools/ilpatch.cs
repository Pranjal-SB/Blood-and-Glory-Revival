// IL patcher for Blood & Glory 1.1.6 (com.glu.gladiator, Unity 3.4.2f2).
//
// Works on the compiled assemblies with Mono.Cecil, so the manifest, references, attributes
// and resources stay exactly as Glu shipped them. Decompiling to IL and reassembling with ilasm
// was tried first and produces a netmodule that Mono will not load.
//
// Usage: ilpatch <in-dir> <out-dir>
//   <in-dir> holds the original Assembly-CSharp.dll and Assembly-CSharp-firstpass.dll.
// Written for the csc.exe in .NET Framework 4 (C# 5), so no string interpolation or ?.

using System;
using System.IO;
using System.Linq;
using Mono.Cecil;
using Mono.Cecil.Cil;

internal static class Program
{
    private static int Main(string[] args)
    {
        if (args.Length < 2)
        {
            Console.Error.WriteLine("usage: ilpatch <in-dir> <out-dir>   [BG_EXTRA_STUBS=Type::Method,...]");
            return 1;
        }
        string inDir = args[0], outDir = args[1];
        Directory.CreateDirectory(outDir);
        int rc = 0;
        rc |= PatchAssemblyCSharp(Path.Combine(inDir, "Assembly-CSharp.dll"),
                                  Path.Combine(outDir, "Assembly-CSharp.dll"));
        rc |= PatchFirstPass(Path.Combine(inDir, "Assembly-CSharp-firstpass.dll"),
                             Path.Combine(outDir, "Assembly-CSharp-firstpass.dll"));
        return rc;
    }

    // Debug aid: BG_EXTRA_STUBS="Type::Method,Type::Method" stubs extra methods in both
    // assemblies, so a crash can be bisected without editing this file. Leave it unset for a
    // normal build.
    private static int ApplyExtraStubs(AssemblyDefinition asm)
    {
        string spec = Environment.GetEnvironmentVariable("BG_EXTRA_STUBS");
        if (string.IsNullOrEmpty(spec))
            return 0;
        int rc = 0;
        foreach (string item in spec.Split(','))
        {
            string s = item.Trim();
            if (s.Length == 0)
                continue;
            int sep = s.IndexOf("::", StringComparison.Ordinal);
            if (sep <= 0)
            {
                Console.Error.WriteLine("  ! bad BG_EXTRA_STUBS entry: " + s);
                rc = 1;
                continue;
            }
            TypeDefinition t = asm.MainModule.GetType(s.Substring(0, sep).Trim());
            if (t == null)
                continue;   // not in this assembly; the other one may own it
            string meth = s.Substring(sep + 2).Trim();
            MethodDefinition md = t.Methods.FirstOrDefault(x => x.Name == meth && x.Body != null);
            if (md == null)
                continue;   // lenient: a shotgun list may name methods that don't exist here
            rc |= StubAuto(asm, t.FullName, meth, "BG_EXTRA_STUBS (bisect)");
        }
        return rc;
    }

    private static AssemblyDefinition Read(string path)
    {
        var rp = new ReaderParameters { ReadSymbols = false, InMemory = true };
        return AssemblyDefinition.ReadAssembly(path, rp);
    }

    private static int Save(AssemblyDefinition asm, string path)
    {
        asm.Write(path, new WriterParameters { WriteSymbols = false });
        asm.Dispose();
        return 0;
    }

    private static MethodDefinition Find(AssemblyDefinition asm, string typeName, string method)
    {
        TypeDefinition t = asm.MainModule.GetType(typeName);
        if (t == null)
        {
            Console.Error.WriteLine("  ! type not found: " + typeName);
            return null;
        }
        MethodDefinition m = t.Methods.FirstOrDefault(x => x.Name == method);
        if (m == null)
        {
            Console.Error.WriteLine("  ! method not found: " + typeName + "::" + method);
            return null;
        }
        if (m.Body == null)
        {
            Console.Error.WriteLine("  ! no body: " + typeName + "::" + method);
            return null;
        }
        return m;
    }

    // ---------------------------------------------------------------- Assembly-CSharp

    private static int PatchAssemblyCSharp(string inPath, string outPath)
    {
        Console.WriteLine("== " + Path.GetFileName(inPath));
        AssemblyDefinition asm = Read(inPath);
        if (PatchFlurry(asm) != 0) return 1;
        if (ApplyExtraStubs(asm) != 0) return 1;
        return Save(asm, outPath);
    }

    // ------------------------------------------------------------------ FlurryManager (analytics)
    //
    // The bug behind both the stuck tutorial fight and the Mono
    // "object.c:1710 condition `class' not met" abort. FlurryManager's inspector references
    // (_leagueManager, _gameManager) are null in this build, so its logging methods throw
    // NullReferenceException. The throws happen inside coroutines such as
    // CombatController.ShowPlayerVictoryFeedback, which kills the coroutine (no result window
    // after a win). When the frame was entered from native code, Mono 2.6 turns the unhandled
    // exception into that assert.
    //
    // Flurry is analytics against a dead server and has 109 call sites, so every method becomes
    // a no-op instead of guarding each field. Kept: constructors, get_Instance (callers
    // null-check it) and GetAbsoluteTimeInSeconds (a pure clock helper with 94 callers).
    // PlayerReduceHitPoints(ref float) is stubbed too. A ref parameter is already initialised
    // by the caller, so an empty body is valid.
    //
    // This also covers GenerateUniqueIdentifier, whose unguarded getDeviceId() JNI call throws
    // SecurityException on Android 10+ and made ART abort the process. It now returns null.
    private static int PatchFlurry(AssemblyDefinition asm)
    {
        TypeDefinition t = asm.MainModule.GetType("FlurryManager");
        if (t == null)
        {
            Console.Error.WriteLine("  ! type not found: FlurryManager");
            return 1;
        }
        var keep = new System.Collections.Generic.HashSet<string>
        {
            ".ctor", ".cctor", "get_Instance", "GetAbsoluteTimeInSeconds",
        };
        int n = 0;
        foreach (MethodDefinition m in t.Methods)
        {
            if (keep.Contains(m.Name) || m.Body == null || m.IsAbstract)
                continue;
            if (StubBody(m) != 0)
                continue;
            n++;
        }
        Console.WriteLine("   FlurryManager".PadRight(31) + " -> " + n
                          + " analytics methods neutralised (controls preserved)");
        return 0;
    }

    // ------------------------------------------------- Assembly-CSharp-firstpass

    private static int PatchFirstPass(string inPath, string outPath)
    {
        Console.WriteLine("== " + Path.GetFileName(inPath));
        AssemblyDefinition asm = Read(inPath);

        int rc = 0;
        // Each of these has exactly one caller, inside AppManager::downloadObb:
        //   FirstLaunch()   forcing false skips removeObsolete/startDownload
        //   NeedsObb(...)   forcing false takes `else { IgnoreObb = true; }`, so the
        //                      `while (!IgnoreObb && !checkDownlad)` loop exits on first test
        // Together they stop ObbFacade.startDownload, i.e. DownloaderActivity and the bundled
        // Google LVL code that binds an implicit ILicensingService intent (crashes on 5.0+).
        rc |= Stub(asm, "AppManager", "FirstLaunch", OpCodes.Ldc_I4_0,
                   "skips first-launch download/update branch");
        rc |= Stub(asm, "AppManager", "NeedsObb", OpCodes.Ldc_I4_0,
                   "forces IgnoreObb = true; download loop exits immediately");
        // Makes boot skip DoDownloadBundles and go to DoLoadBundles, which resolves bundle URLs
        // to jar:file://<apk>!/assets/Bundles/ and extracts the intro movie from the APK.
        rc |= Stub(asm, "AppManager", "IsDatabaseCached", OpCodes.Ldc_I4_1,
                   "skips DoDownloadBundles; bundles load from the APK itself");

        rc |= PatchInAppPurchase(asm);
        rc |= PatchDeadTelemetry(asm);
        rc |= PatchNotifications(asm);
        rc |= PatchWallet(asm);
        rc |= PatchEtcetera(asm);
        rc |= ApplyExtraStubs(asm);

        if (rc != 0) return rc;
        return Save(asm, outPath);
    }

    // ------------------------------------------------------------------ Prime31 Etcetera
    //
    // GameManager.Awake replays queued push and local notifications on every launch. The push
    // service behind them is gone and the queues are always empty. These were stubbed while
    // hunting the object.c:1710 assert (the real cause turned out to be FlurryManager, above)
    // and are kept because they only ever talk to a dead service.
    private static int PatchEtcetera(AssemblyDefinition asm)
    {
        int rc = 0;
        rc |= StubAuto(asm, "EtceteraManager", "restoreReceivedPushNotifications",
                       "dead push service; queues are empty anyway");
        rc |= StubAuto(asm, "EtceteraTwoManager", "restoreReceivedLocalNotifications",
                       "dead notification service; queues are empty anyway");
        return rc;
    }

    // ------------------------------------------------------------------ GWallet / libgwallet
    //
    // GameManager.Awake attaches GWalletBehavior on its own, separately from CInAppPurchase.
    // Its Awake calls into libgwallet.so, which binds the retired Google Market billing service,
    // and that bind aborted earlier builds. Stubbing the behaviour means libgwallet never
    // initialises. CheckGGN/OpenGGN talk to Glu's social backend, which is also gone.
    private static int PatchWallet(AssemblyDefinition asm)
    {
        int rc = 0;
        rc |= StubAuto(asm, "GWalletBehavior", "Awake", "libgwallet never initialised");
        rc |= StubAuto(asm, "GWalletBehavior", "Update", "no native wallet polling");
        rc |= StubAuto(asm, "GWalletBehavior", "OnApplicationPause", "no native wallet suspend");
        rc |= StubAuto(asm, "GWalletBehavior", "OnApplicationQuit", "no native wallet destroy");
        rc |= StubAuto(asm, "GWalletBehavior", "CheckGGN", "dead Glu social backend");
        rc |= StubAuto(asm, "GWalletBehavior", "OpenGGN", "dead Glu social backend");
        return rc;
    }

    // ------------------------------------------------------------------ dead telemetry
    //
    // Every server this game talks to is gone, so each SDK now runs its failure paths, which
    // were never exercised in 2012. PlayHaven's failure path calls back into
    // PlayHavenManager.HandleNativeEvent with an error payload the JSON parser can choke on,
    // from a native frame where nothing catches the exception. PlayHaven is ads and
    // cross-promotion only, so all of its entry points become no-ops. That also removes the
    // DNS timeouts at startup.
    private static int PatchDeadTelemetry(AssemblyDefinition asm)
    {
        int rc = 0;
        rc |= StubVoid(asm, "PlayHavenManager", "HandleNativeEvent",
                       "dead ad/analytics; the current assert site");
        rc |= StubVoid(asm, "PlayHavenManager", "Awake", "no dead-network init");
        rc |= StubVoid(asm, "PlayHavenManager", "Start", "no dead-network requests");
        rc |= StubVoid(asm, "PlayHavenManager", "OnEnable", "no dead-network badge requests");
        rc |= StubVoid(asm, "PlayHavenManager", "OpenNotification", "no dead-network open");
        rc |= StubVoid(asm, "PlayHavenManager", "BadgeRequest", "no dead-network badge poll");
        rc |= StubVoid(asm, "PlayHavenManager", "PollForBadgeRequests", "no dead-network badge poll");
        rc |= StubVoid(asm, "PlayHavenManager", "ContentRequest", "no dead-network content");
        rc |= StubVoid(asm, "PlayHavenManager", "ShowCrossPromotionWidget", "no dead cross-promo ads");
        return rc;
    }

    // ------------------------------------------------------------------ in-app purchase
    //
    // On-device abort (signal 6, houdini backtrace into libunity.so):
    //   I GluGame : init (google)
    //   I GluGame : CheckBillingSupported / binding to Market billing service
    //   I IAPNative: [IAP_Init] - GameManager        <- last game line before death
    // The legacy Google Play *Market* billing service no longer exists. bindService against it
    // throws IllegalArgumentException, the exception crosses back into native code with no Java
    // frame to catch it, and ART aborts the process. Same failure class as the old
    // getDeviceId crash.
    //
    // CInAppPurchase's IAP_* members are native imports into libIAP.so, so they can't be made
    // safe from managed code. Instead every managed wrapper is rewritten so none of them is
    // reached. Init still stores the delegate, so the game's listener wiring stays intact.
    private static int PatchInAppPurchase(AssemblyDefinition asm)
    {
        const string T = "CInAppPurchase";
        int rc = 0;

        MethodDefinition init = Find(asm, T, "Init");
        if (init == null) return 1;
        FieldDefinition f = init.DeclaringType.Fields.FirstOrDefault(
            x => x.Name == "m_InAppPurchaseDelegate");
        if (f == null)
        {
            Console.Error.WriteLine("  ! CInAppPurchase::m_InAppPurchaseDelegate not found");
            return 1;
        }
        init.Body.ExceptionHandlers.Clear();
        ILProcessor iil = init.Body.GetILProcessor();
        init.Body.Instructions.Clear();
        iil.Append(iil.Create(OpCodes.Ldarg_0));
        iil.Append(iil.Create(OpCodes.Stsfld, f));
        iil.Append(iil.Create(OpCodes.Ret));
        init.Body.MaxStackSize = 8;
        Console.WriteLine("   " + T + "::Init".PadRight(30) + " -> store delegate, skip native IAP_Init");

        // The store is dead, but the whole grant pipeline is managed code, so a purchase can be
        // completed locally. The real flow is:
        //
        //   BuyHelper.ProcessRemotePurchase        -> ShowLoadingPopup, RemotePurchase.CanMakePaiments
        //   RemotePurchase.CanMakePaiments         -> EventCanMakePaiments(CInAppPurchase.IsAvailable())
        //   BuyHelper.RemoteCanMakePaiments(true)  -> RemotePurchase.RequestProductData(id)
        //   RemotePurchase.RequestProductData      -> fully managed, fires EventProductDataReceived
        //   BuyHelper.RemoteProductDataReceived    -> RemotePurchase.PurchaseProduct(id, 1) [tail call]
        //   RemotePurchase.PurchaseProduct         -> CInAppPurchase.BuyProduct(id)      <- injected here
        //   ...native libIAP would call back into:
        //   CInAppPurchase.Callback_BuyProductComplete(param)  <- plain managed, parses param string
        //   RemotePurchase.IAPDelegate.BuyProductComplete      -> EventPurchaseSucessfull(id, 1)
        //   BuyHelper.RemotePurchaseSucessfull                 -> BuySuccessed() grants the item
        //
        // Callback_BuyProductComplete is plain managed code that parses a tag-framed string, so
        // BuyProduct calls it directly with a made-up "purchased" payload instead of building
        // transaction objects in IL.
        //
        // IsAvailable has to return true, otherwise the game shows "shop unavailable". The
        // product id is passed through unchanged because RemotePurchaseSucessfull compares it
        // with IapCost.IapIdAndroid.ToLower().Trim(), which is the string that arrived here.
        const string IapPrefix =
            "<UnityIAP_Key=BuyProductState>BP_COMPLETE</UnityIAP_Key>"
          + "<UnityIAP_Key=Transaction>"
          + "<UnityIAP_Key=TransactionState>TransactionStatePurchased</UnityIAP_Key>"
          + "<UnityIAP_Key=ProductIdentifier>";
        const string IapSuffix = "</UnityIAP_Key></UnityIAP_Key>";

        rc |= Stub(asm, T, "IsAvailable", OpCodes.Ldc_I4_1, "billing available (purchases granted locally)");
        rc |= Stub(asm, T, "IsTransactionActive", OpCodes.Ldc_I4_0, "no transaction");
        rc |= Stub(asm, T, "IsSubscriptionAvailable", OpCodes.Ldc_I4_0, "no subscription");
        rc |= Stub(asm, T, "AllowsConcurrentOperations", OpCodes.Ldc_I4_1, "inert default");
        rc |= StubVoid(asm, T, "SyncTransactions", "no native IAP_SyncTransactions");
        rc |= StubVoid(asm, T, "RequestProductData", "no native IAP_RequestProductData");
        rc |= StubVoid(asm, T, "HandleUpdate", "no native IAP_HandleUpdate");

        MethodDefinition buy = Find(asm, T, "BuyProduct");
        MethodDefinition complete = Find(asm, T, "Callback_BuyProductComplete");
        if (buy == null || complete == null)
        {
            Console.Error.WriteLine("  ! CInAppPurchase::BuyProduct or Callback_BuyProductComplete missing");
            return 1;
        }
        ModuleDefinition mod = asm.MainModule;
        // Build the String.Concat reference by hand. Importing the host's System.String would
        // bind this .NET 2.0-era assembly to the .NET 4 corlib.
        var strType = new TypeReference("System", "String", mod, mod.TypeSystem.CoreLibrary);
        var concat = new MethodReference("Concat", mod.TypeSystem.String, strType) { HasThis = false };
        for (int i = 0; i < 3; i++)
            concat.Parameters.Add(new ParameterDefinition(mod.TypeSystem.String));

        buy.Body.ExceptionHandlers.Clear();
        ILProcessor bil = buy.Body.GetILProcessor();
        buy.Body.Instructions.Clear();
        bil.Append(bil.Create(OpCodes.Ldstr, IapPrefix));
        bil.Append(bil.Create(OpCodes.Ldarg_0));            // `product` (BuyProduct is static)
        bil.Append(bil.Create(OpCodes.Ldstr, IapSuffix));
        bil.Append(bil.Create(OpCodes.Call, concat));
        bil.Append(bil.Create(OpCodes.Call, complete));
        bil.Append(bil.Create(OpCodes.Ret));
        buy.Body.MaxStackSize = 8;
        Console.WriteLine("   " + T + "::BuyProduct".PadRight(30)
                          + " -> Callback_BuyProductComplete(BP_COMPLETE, product)  (local grant)");
        return rc;
    }

    private static int StubVoid(AssemblyDefinition asm, string typeName, string method, string note)
    {
        MethodDefinition m = Find(asm, typeName, method);
        if (m == null) return 1;
        m.Body.ExceptionHandlers.Clear();
        ILProcessor il = m.Body.GetILProcessor();
        m.Body.Instructions.Clear();
        il.Append(il.Create(OpCodes.Ret));
        m.Body.MaxStackSize = 8;
        Console.WriteLine("   " + typeName + "::" + method.PadRight(18) + " -> ret   (" + note + ")");
        return 0;
    }

    // Stub a method so it returns the default value of its own return type.
    private static int StubAuto(AssemblyDefinition asm, string typeName, string method, string note)
    {
        MethodDefinition m = Find(asm, typeName, method);
        if (m == null || StubBody(m) != 0) return 1;
        string ret = m.ReturnType.FullName;
        Console.WriteLine("   " + typeName + "::" + method.PadRight(26) + " -> "
                          + (ret == "System.Void" ? "ret" : "default(" + ret + ")") + "   (" + note + ")");
        return 0;
    }

    // Rewrite an already-resolved method into `default(returnType); ret`. Returns 1 if the method
    // cannot be stubbed (e.g. it is native/preservesig, so it has no body to rewrite).
    private static int StubBody(MethodDefinition m)
    {
        if (m.Body == null)
            return 1;
        m.Body.ExceptionHandlers.Clear();
        ILProcessor il = m.Body.GetILProcessor();
        m.Body.Instructions.Clear();
        TypeReference rt = m.ReturnType;
        string ret = rt.FullName;
        if (ret != "System.Void")
        {
            switch (ret)
            {
                case "System.Boolean":
                case "System.Int32":
                    il.Append(il.Create(OpCodes.Ldc_I4_0));
                    break;
                case "System.Int64":
                    il.Append(il.Create(OpCodes.Ldc_I4_0));
                    il.Append(il.Create(OpCodes.Conv_I8));
                    break;
                case "System.Single":
                case "System.Double":
                    il.Append(il.Create(OpCodes.Ldc_R4, 0f));
                    break;
                case "System.String":
                    il.Append(il.Create(OpCodes.Ldnull));
                    break;
                default:
                    if (rt.IsValueType && !rt.IsPrimitive)
                    {
                        var v = new VariableDefinition(rt);
                        m.Body.Variables.Add(v);
                        m.Body.InitLocals = true;
                        il.Append(il.Create(OpCodes.Ldloca, v));
                        il.Append(il.Create(OpCodes.Initobj, rt));
                        il.Append(il.Create(OpCodes.Ldloc, v));
                    }
                    else
                    {
                        il.Append(il.Create(OpCodes.Ldnull));
                    }
                    break;
            }
        }
        il.Append(il.Create(OpCodes.Ret));
        m.Body.MaxStackSize = 8;
        return 0;
    }

    // ------------------------------------------------------------------ notifications / ngserv
    //
    // CPushNotification and CLocalNotification are the only managed callers of libngserv, Glu's
    // push and local-notification library. Both features need servers that no longer exist.
    // With the public wrappers stubbed, no P/Invoke is ever issued, so Mono never loads the
    // library and its native callbacks are never registered.
    private static int PatchNotifications(AssemblyDefinition asm)
    {
        int rc = 0;
        rc |= StubAuto(asm, "CPushNotification", "Init", "libngserv never initialised");
        rc |= StubAuto(asm, "CPushNotification", "Destory", "no native NGS_Destory");
        rc |= StubAuto(asm, "CPushNotification", "Pause", "no native NGS_Pause");
        rc |= StubAuto(asm, "CPushNotification", "Resume", "no native NGS_Resume");
        rc |= StubAuto(asm, "CPushNotification", "ToggleEnable", "push has no backend");
        rc |= StubAuto(asm, "CPushNotification", "IsEnabled", "push reported off");
        rc |= StubAuto(asm, "CLocalNotification", "ToggleEnable", "local notifications off");
        rc |= StubAuto(asm, "CLocalNotification", "ScheduleNotification", "no native schedule");
        rc |= StubAuto(asm, "CLocalNotification", "CancelAllLocalNotifications", "no native cancel");
        rc |= StubAuto(asm, "CLocalNotification", "ClearBadgeCount", "no native badge");
        rc |= StubAuto(asm, "CLocalNotification", "DecreaseBadgeCountBy", "no native badge");
        rc |= StubAuto(asm, "CLocalNotification", "IsSupported", "reported unsupported");
        return rc;
    }

    private static int Stub(AssemblyDefinition asm, string typeName, string method, OpCode retValue,
                            string note)
    {
        MethodDefinition m = Find(asm, typeName, method);
        if (m == null) return 1;
        m.Body.ExceptionHandlers.Clear();
        ILProcessor il = m.Body.GetILProcessor();
        m.Body.Instructions.Clear();
        il.Append(il.Create(retValue));
        il.Append(il.Create(OpCodes.Ret));
        m.Body.MaxStackSize = 8;
        Console.WriteLine("   " + typeName + "::" + method.PadRight(18) + " -> "
                          + retValue.ToString().PadRight(9) + " ret   (" + note + ")");
        return 0;
    }
}
