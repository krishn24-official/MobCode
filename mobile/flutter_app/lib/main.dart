// Mobile Controller - Phase 1 / Phase 2 client
//
// One screen:
//  - enter your laptop's Tailscale IP
//  - list files in the project
//  - tap a file to view it
//  - type a prompt, send it, see the AI response
//
// No design polish yet. This exists to prove the pipe works end to end.

import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:web_socket_channel/web_socket_channel.dart';
import 'package:firebase_core/firebase_core.dart';
import 'package:firebase_messaging/firebase_messaging.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'terminal_screen.dart';
import 'folder_browser_screen.dart';
import 'firebase_options.dart';

void main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await Firebase.initializeApp(
    options: DefaultFirebaseOptions.currentPlatform,
  );
  runApp(const MobileControllerApp());
}

class MobileControllerApp extends StatelessWidget {
  const MobileControllerApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Mobile Controller',
      theme: ThemeData(useMaterial3: true, colorSchemeSeed: Colors.indigo),
      home: const HomeScreen(),
    );
  }
}

// ---------------------------------------------------------------------------
// Tree node model
// ---------------------------------------------------------------------------
class FileNode {
  final String name;
  final String type; // "dir" or "file"
  final String? path; // only for files
  final List<FileNode> children;
  bool expanded;

  FileNode({
    required this.name,
    required this.type,
    this.path,
    this.children = const [],
    this.expanded = false,
  });

  factory FileNode.fromJson(Map<String, dynamic> json) {
    return FileNode(
      name: json['name'] as String,
      type: json['type'] as String,
      path: json['path'] as String?,
      children: json['children'] != null
          ? (json['children'] as List)
              .map((c) => FileNode.fromJson(c as Map<String, dynamic>))
              .toList()
          : [],
      expanded: false,
    );
  }
}

// What the Accept / Reject buttons currently act on.
enum ReviewMode {
  none,
  // agy finished a prompt in this session and changed the file on disk.
  promptAgy,
  // A provider returned new file content that has not been written yet.
  promptWrite,
  // The file has uncommitted git changes we did not see being made
  // (e.g. agy finished while the app was in the background). These may
  // include the user's own manual edits.
  uncommitted,
}

// ---------------------------------------------------------------------------
// Home screen
// ---------------------------------------------------------------------------
class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key});

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> with WidgetsBindingObserver {
  final _serverController = TextEditingController(text: 'http://100.x.x.x:8000');
  final _tokenController = TextEditingController();
  final _promptController = TextEditingController();

  FileNode? _tree;
  String? _currentProjectRoot;
  String? _selectedFile;
  String _fileContent = '';
  String _aiResponse = '';
  String _diffText = '';
  String _newContent = '';
  bool _loading = false;
  String? _error;

  ReviewMode _review = ReviewMode.none;

  List<Map<String, dynamic>> _models = [];
  int? _modelIndex;

  String get _provider =>
      _modelIndex == null ? 'gemini' : _models[_modelIndex!]['provider'] as String;
  String get _model =>
      _modelIndex == null ? '' : _models[_modelIndex!]['name'] as String;

  final _previewUrlController = TextEditingController();
  late final WebViewController _webViewController;
  bool _previewLoading = false;
  String? _previewError;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _webViewController = WebViewController()
      ..setJavaScriptMode(JavaScriptMode.unrestricted)
      ..setNavigationDelegate(
        NavigationDelegate(
          onPageStarted: (String url) {
            setState(() {
              _previewLoading = true;
              _previewError = null;
            });
          },
          onPageFinished: (String url) {
            setState(() {
              _previewLoading = false;
            });
          },
          onWebResourceError: (WebResourceError error) {
            setState(() {
              _previewLoading = false;
              _previewError = 'Failed to load: ${error.description}';
            });
          },
        ),
      );
  }

  void _loadPreview() {
    final url = _previewUrlController.text.trim();
    if (url.isNotEmpty) {
      _webViewController.loadRequest(Uri.parse(url));
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _previewUrlController.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      if (_selectedFile != null) {
        // Auto-refresh the file when returning from background
        // (e.g. after viewing a push notification) to fetch generated changes
        _openFile(_selectedFile!, keepReview: true);
      }
    }
  }

  String get _baseUrl => _serverController.text.trim();

  Future<void> _fetchFiles() async {
    setState(() {
      _loading = true;
      _error = null;
      _selectedFile = null;
      _fileContent = '';
      _aiResponse = '';
      _diffText = '';
      _newContent = '';
      _review = ReviewMode.none;
      _currentProjectRoot = null;
    });
    try {
      final res = await http.get(
        Uri.parse('$_baseUrl/files'),
        headers: {'X-API-Token': _tokenController.text.trim(), 'Connection': 'close'},
      );
      if (res.statusCode != 200) throw Exception('Server returned ${res.statusCode}');
      
      final projRes = await http.get(
        Uri.parse('$_baseUrl/project'),
        headers: {'X-API-Token': _tokenController.text.trim(), 'Connection': 'close'},
      );
      String? rootStr;
      if (projRes.statusCode == 200) {
        final data = jsonDecode(projRes.body);
        rootStr = data['project_root'] as String?;
      }
      
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      setState(() {
        _tree = FileNode.fromJson(data['tree'] as Map<String, dynamic>);
        _tree!.expanded = true; // expand root by default
        if (rootStr != null) {
          _currentProjectRoot = rootStr;
        }
      });
      await _fetchModels();
      _setupPushNotifications();
    } catch (e) {
      setState(() => _error = 'Could not reach server: $e');
    } finally {
      setState(() => _loading = false);
    }
  }

  Future<void> _fetchModels() async {
    try {
      final res = await http.get(
        Uri.parse('$_baseUrl/models'),
        headers: {'X-API-Token': _tokenController.text.trim(), 'Connection': 'close'},
      );
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body);
        final list = (data['models'] as List).cast<Map<String, dynamic>>();
        // Keep the previous selection if it is still offered.
        final prevProvider = _modelIndex != null ? _provider : null;
        final prevModel = _modelIndex != null ? _model : null;
        final keepIndex = list.indexWhere(
            (m) => m['provider'] == prevProvider && m['name'] == prevModel);
        setState(() {
          _models = list;
          _modelIndex = keepIndex >= 0 ? keepIndex : (list.isEmpty ? null : 0);
        });
      }
    } catch (e) {
      // ignore
    }
  }

  Future<void> _setupPushNotifications() async {
    final messaging = FirebaseMessaging.instance;
    final settings = await messaging.requestPermission();
    if (settings.authorizationStatus == AuthorizationStatus.authorized || 
        settings.authorizationStatus == AuthorizationStatus.provisional) {
      
      try {
        final token = await messaging.getToken();
        if (token != null) {
          await _registerDeviceToken(token);
        }
      } catch (e) {
        debugPrint('Failed to get FCM token: $e');
      }
      
      messaging.onTokenRefresh.listen((newToken) {
        _registerDeviceToken(newToken);
      });
      
      FirebaseMessaging.onMessageOpenedApp.listen((RemoteMessage message) {
        debugPrint('Notification clicked! $message');
      });
    }
  }

  Future<void> _registerDeviceToken(String token) async {
    try {
      await http.post(
        Uri.parse('$_baseUrl/register-device'),
        headers: {
          'Content-Type': 'application/json',
          'X-API-Token': _tokenController.text.trim(),
          'Connection': 'close',
        },
        body: jsonEncode({'token': token}),
      );
    } catch (e) {
      debugPrint('Failed to register device token: $e');
    }
  }

  /// Loads [path]. With [keepReview], a pending review for the same file is
  /// kept (used when refreshing after a prompt or on app resume).
  /// With [keepError], an error already on screen is not cleared (used for
  /// the refresh after a prompt, so the prompt's error stays visible).
  /// With [detectUncommitted] false, uncommitted git changes are not offered
  /// for review (used right after the user accepted and saved an edit).
  Future<void> _openFile(String path,
      {bool keepReview = false,
      bool keepError = false,
      bool detectUncommitted = true}) async {
    final keep = keepReview && path == _selectedFile && _review != ReviewMode.none;
    setState(() {
      _loading = true;
      if (!keepError) _error = null;
      _selectedFile = path;
      if (!keep) {
        _review = ReviewMode.none;
        _aiResponse = '';
        _diffText = '';
        _newContent = '';
      }
    });
    try {
      final t = DateTime.now().millisecondsSinceEpoch;
      final res = await http.get(
        Uri.parse('$_baseUrl/file?path=$path&t=$t'),
        headers: {'X-API-Token': _tokenController.text.trim(), 'Connection': 'close'},
      );
      if (res.statusCode != 200) throw Exception('Server returned ${res.statusCode}');
      final data = jsonDecode(res.body) as Map<String, dynamic>;
      setState(() => _fileContent = data['content'] as String);

      final diffRes = await http.get(
        Uri.parse('$_baseUrl/file-diff?path=$path&t=$t'),
        headers: {'X-API-Token': _tokenController.text.trim(), 'Connection': 'close'},
      );
      if (diffRes.statusCode == 200) {
        final diffData = jsonDecode(diffRes.body) as Map<String, dynamic>;
        final diffStr = (diffData['diff'] as String?) ?? '';
        final hasDiff = diffStr.trim().isNotEmpty;
        setState(() {
          // In promptWrite the diff comes from the AI response, not git.
          if (_review == ReviewMode.promptWrite) return;
          if (hasDiff) {
            if (_review == ReviewMode.none && !detectUncommitted) return;
            _diffText = diffStr;
            if (_review == ReviewMode.none) {
              _review = ReviewMode.uncommitted;
              _aiResponse = 'This file has uncommitted changes. They may include '
                  'your own edits as well as changes made by agy.';
            }
          } else if (_review == ReviewMode.promptAgy) {
            _review = ReviewMode.none;
            _diffText = '';
            _aiResponse = 'agy finished, but this file has no uncommitted changes.';
          } else if (_review == ReviewMode.uncommitted) {
            _review = ReviewMode.none;
            _diffText = '';
            _aiResponse = '';
          }
        });
      }
    } catch (e) {
      setState(() => _error = 'Could not open file: $e');
    } finally {
      setState(() => _loading = false);
    }
  }

  Future<void> _sendPrompt() async {
    if (_selectedFile == null || _promptController.text.trim().isEmpty) return;
    setState(() {
      _loading = true;
      _error = null;
    });

    // Capture now: the user may change the dropdown while the prompt runs.
    final sentProvider = _provider;

    try {
      final wsUrlStr = '${_baseUrl.replaceFirst('http', 'ws')}/ws/prompt?token=${_tokenController.text.trim()}';
      final channel = WebSocketChannel.connect(Uri.parse(wsUrlStr));

      channel.sink.add(jsonEncode({
        'path': _selectedFile,
        'prompt': _promptController.text.trim(),
        'provider': _provider,
        'model': _model,
      }));

      channel.stream.listen(
        (message) {
          final data = jsonDecode(message) as Map<String, dynamic>;

          if (data.containsKey('error')) {
            setState(() {
              _error = data['error'] as String;
              _loading = false;
            });
            channel.sink.close();
          } else if (data['status'] == 'processing') {
            // Keep loading
          } else {
            // Done
            final diff = (data['diff'] as String?) ?? '';
            final newContent = (data['new_content'] as String?) ?? '';
            setState(() {
              _aiResponse = data['ai_response'] as String;
              _diffText = diff;
              _newContent = newContent;
              if (sentProvider == 'agy') {
                _review = diff.trim().isNotEmpty ? ReviewMode.promptAgy : ReviewMode.none;
              } else {
                _review = newContent.isNotEmpty ? ReviewMode.promptWrite : ReviewMode.none;
              }
              _loading = false;
            });
            channel.sink.close();
          }
        },
        onError: (e) {
          setState(() {
            _error = 'WebSocket error: $e';
            _loading = false;
          });
          if (_selectedFile != null) {
            _openFile(_selectedFile!, keepReview: true, keepError: true);
          }
        },
        onDone: () {
          if (_loading) {
            setState(() {
              _loading = false;
            });
          }
          if (_selectedFile != null) {
            _openFile(_selectedFile!, keepReview: true, keepError: true);
          }
        },
      );
    } catch (e) {
      setState(() {
        _error = 'WebSocket connection failed: $e';
        _loading = false;
      });
    }
  }

  Future<bool> _confirm(String title, String body, String action) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(title),
        content: Text(body),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Cancel'),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(action, style: const TextStyle(color: Colors.red)),
          ),
        ],
      ),
    );
    return ok == true;
  }

  Future<void> _acceptChanges() async {
    final file = _selectedFile;
    if (file == null || _review == ReviewMode.none) return;
    if (_review == ReviewMode.promptWrite && _newContent.isEmpty) return;
    if (_review == ReviewMode.uncommitted &&
        !await _confirm(
          'Commit uncommitted changes?',
          'This commits every uncommitted change in $file, including any '
              'edits you made yourself, with the message "Applied AI changes".',
          'Commit',
        )) {
      return;
    }
    setState(() {
      _loading = true;
      _error = null;
    });
    final wasWrite = _review == ReviewMode.promptWrite;
    try {
      if (!wasWrite) {
        final res = await http.post(
          Uri.parse('$_baseUrl/commit'),
          headers: {
            'Content-Type': 'application/json',
            'X-API-Token': _tokenController.text.trim(),
          },
          body: jsonEncode({'path': _selectedFile}),
        );
        if (res.statusCode != 200) throw Exception('Server returned ${res.statusCode}');
      } else {
        final res = await http.post(
          Uri.parse('$_baseUrl/write'),
          headers: {
            'Content-Type': 'application/json',
            'X-API-Token': _tokenController.text.trim(),
          },
          body: jsonEncode({
            'path': _selectedFile,
            'new_content': _newContent,
          }),
        );
        if (res.statusCode != 200) throw Exception('Server returned ${res.statusCode}');
      }
      
      // Clear AI section and refresh file
      _promptController.clear();
      await _openFile(file, detectUncommitted: !wasWrite);
      if (wasWrite) {
        setState(() => _aiResponse = 'Saved to $file (not committed).');
      }
    } catch (e) {
      setState(() => _error = 'Accept failed: $e');
    } finally {
      setState(() => _loading = false);
    }
  }

  Future<void> _rejectChanges() async {
    // promptWrite content was never written to disk, so there is nothing to
    // revert; only uncommitted changes on disk need git checkout.
    if (_review == ReviewMode.promptAgy || _review == ReviewMode.uncommitted) {
      final ok = await _confirm(
        'Discard changes?',
        'This runs git checkout on $_selectedFile and permanently discards '
            'every uncommitted change in it'
            '${_review == ReviewMode.uncommitted ? ', including any edits you made yourself' : ''}. '
            'This cannot be undone.',
        'Discard',
      );
      if (!ok) return;
      setState(() {
        _loading = true;
        _error = null;
      });
      try {
        final res = await http.post(
          Uri.parse('$_baseUrl/revert'),
          headers: {
            'Content-Type': 'application/json',
            'X-API-Token': _tokenController.text.trim(),
          },
          body: jsonEncode({'path': _selectedFile}),
        );
        if (res.statusCode != 200) throw Exception('Server returned ${res.statusCode}');
        if (_selectedFile != null) {
          await _openFile(_selectedFile!);
        }
      } catch (e) {
        setState(() => _error = 'Revert failed: $e');
      } finally {
        setState(() => _loading = false);
      }
    }
    setState(() {
      _review = ReviewMode.none;
      _aiResponse = '';
      _diffText = '';
      _newContent = '';
    });
  }

  void _openFolderBrowser(BuildContext context) async {
    final result = await Navigator.push(
      context,
      MaterialPageRoute(
        builder: (context) => FolderBrowserScreen(
          baseUrl: _baseUrl,
          token: _tokenController.text.trim(),
        ),
      ),
    );
    if (result == true) {
      _fetchFiles(); // refresh if project changed
    }
  }

  // -------------------------------------------------------------------------
  // Build the expandable tree recursively
  // -------------------------------------------------------------------------
  List<Widget> _buildTreeWidgets(FileNode node, int depth) {
    final widgets = <Widget>[];

    if (node.type == 'dir') {
      // Don't show root node itself, just its children
      if (depth > 0) {
        widgets.add(
          InkWell(
            onTap: () {
              setState(() => node.expanded = !node.expanded);
            },
            child: Padding(
              padding: EdgeInsets.only(left: depth * 16.0, top: 4, bottom: 4),
              child: Row(
                children: [
                  Icon(
                    node.expanded ? Icons.folder_open : Icons.folder,
                    size: 20,
                    color: Colors.amber.shade700,
                  ),
                  const SizedBox(width: 6),
                  Expanded(
                    child: Text(
                      node.name,
                      style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 14),
                    ),
                  ),
                  Icon(
                    node.expanded ? Icons.expand_less : Icons.expand_more,
                    size: 18,
                    color: Colors.grey,
                  ),
                ],
              ),
            ),
          ),
        );
      }

      // Show children if expanded (or if root)
      if (node.expanded || depth == 0) {
        for (final child in node.children) {
          widgets.addAll(_buildTreeWidgets(child, depth > 0 ? depth + 1 : 1));
        }
      }
    } else {
      // File item
      final isSelected = node.path == _selectedFile;
      widgets.add(
        InkWell(
          onTap: () => _openFile(node.path!),
          child: Container(
            color: isSelected ? Colors.indigo.withOpacity(0.1) : null,
            padding: EdgeInsets.only(left: depth * 16.0, top: 4, bottom: 4),
            child: Row(
              children: [
                Icon(
                  Icons.description_outlined,
                  size: 18,
                  color: isSelected ? Colors.indigo : Colors.grey.shade600,
                ),
                const SizedBox(width: 6),
                Expanded(
                  child: Text(
                    node.name,
                    style: TextStyle(
                      fontSize: 13,
                      color: isSelected ? Colors.indigo : null,
                      fontWeight: isSelected ? FontWeight.w600 : FontWeight.normal,
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      );
    }

    return widgets;
  }

  @override
  Widget build(BuildContext context) {
    return DefaultTabController(
      length: 3,
      child: Scaffold(
        appBar: AppBar(
          title: const Text('Mobile Controller'),
          bottom: const TabBar(
            tabs: [
              Tab(text: 'Files'),
              Tab(text: 'Terminal'),
              Tab(text: 'Preview'),
            ],
          ),
        ),
        resizeToAvoidBottomInset: true,
        body: TabBarView(
          children: [
            SingleChildScrollView(
              padding: const EdgeInsets.all(12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
            // Server URL input
            TextField(
              controller: _serverController,
              decoration: const InputDecoration(
                labelText: 'Laptop server URL (Tailscale IP)',
                hintText: 'http://100.x.x.x:8000',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 8),
            TextField(
              controller: _tokenController,
              obscureText: true,
              decoration: const InputDecoration(
                labelText: 'API Token',
                hintText: 'Enter MC_API_TOKEN from .env',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 8),
            ElevatedButton(
              onPressed: _loading ? null : _fetchFiles,
              child: const Text('Connect & list files'),
            ),
            if (_error != null) ...[
              const SizedBox(height: 8),
              Text(_error!, style: const TextStyle(color: Colors.red)),
            ],
            if (_loading) ...[
              const SizedBox(height: 8),
              const LinearProgressIndicator(),
            ],

            // File tree
            const SizedBox(height: 12),
            if (_currentProjectRoot != null) ...[
              Row(
                children: [
                  const Icon(Icons.folder, size: 20, color: Colors.indigo),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      _currentProjectRoot!,
                      style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 13),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                  TextButton.icon(
                    onPressed: () => _openFolderBrowser(context),
                    icon: const Icon(Icons.switch_access_shortcut),
                    label: const Text('Change'),
                  ),
                ],
              ),
              const SizedBox(height: 8),
            ],
            if (_tree != null) ...[
              const Text('Project Files',
                  style: TextStyle(fontWeight: FontWeight.bold, fontSize: 15)),
              const SizedBox(height: 4),
              Container(
                constraints: const BoxConstraints(maxHeight: 250),
                decoration: BoxDecoration(
                  border: Border.all(color: Colors.grey.shade300),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: SingleChildScrollView(
                  padding: const EdgeInsets.symmetric(vertical: 4),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: _buildTreeWidgets(_tree!, 0),
                  ),
                ),
              ),
            ],

            // File content viewer
            if (_selectedFile != null) ...[
              const SizedBox(height: 8),
              Row(
                children: [
                  Expanded(
                    child: Text('📄 $_selectedFile',
                        style: const TextStyle(
                            fontWeight: FontWeight.w600, fontSize: 13, color: Colors.indigo)),
                  ),
                  IconButton(
                    icon: const Icon(Icons.refresh, size: 20, color: Colors.indigo),
                    onPressed: _loading ? null : () => _openFile(_selectedFile!),
                    tooltip: 'Refresh file',
                    padding: EdgeInsets.zero,
                    constraints: const BoxConstraints(),
                  ),
                ],
              ),
            ],
            const Divider(),
            SizedBox(
              height: 200,
              child: SingleChildScrollView(
                child: Text(
                  _fileContent.isEmpty ? '(no file open)' : _fileContent,
                  style: const TextStyle(fontFamily: 'monospace', fontSize: 12),
                ),
              ),
            ),

            // Prompt section
            const Divider(),
            if (_models.isNotEmpty) ...[
              // Indexed by position: model names can contain ':' (e.g. Ollama's
              // "llama3:latest"), so a joined "provider:name" key is unsafe.
              DropdownButton<int>(
                value: _modelIndex,
                isExpanded: true,
                items: [
                  for (var i = 0; i < _models.length; i++)
                    DropdownMenuItem<int>(
                      value: i,
                      child: Text('${_models[i]['provider']} - ${_models[i]['name']}'),
                    ),
                ],
                onChanged: (i) {
                  if (i != null) setState(() => _modelIndex = i);
                },
              ),
              const SizedBox(height: 8),
            ],
            TextField(
              controller: _promptController,
              decoration: const InputDecoration(
                labelText: 'Prompt',
                hintText: 'e.g. Fix the login bug',
                border: OutlineInputBorder(),
              ),
            ),
            const SizedBox(height: 8),
            ElevatedButton(
              onPressed: _loading ? null : _sendPrompt,
              child: const Text('Send prompt'),
            ),
            if (_aiResponse.isNotEmpty) ...[
              const SizedBox(height: 8),
              Container(
                padding: const EdgeInsets.all(8),
                color: Colors.indigo.withOpacity(0.08),
                child: Text(_aiResponse),
              ),
            ],
            if (_review != ReviewMode.none) ...[
              const SizedBox(height: 8),
              Container(
                padding: const EdgeInsets.all(8),
                color: Colors.grey.shade100,
                width: double.infinity,
                child: Text(
                  _diffText.isNotEmpty
                      ? _diffText
                      : '(new content ready: ${_newContent.length} characters)',
                  style: const TextStyle(fontFamily: 'monospace', fontSize: 11),
                ),
              ),
              const SizedBox(height: 8),
              Row(
                mainAxisAlignment: MainAxisAlignment.end,
                children: [
                  TextButton(
                    onPressed: _loading ? null : _rejectChanges,
                    child: const Text('Reject', style: TextStyle(color: Colors.red)),
                  ),
                  const SizedBox(width: 8),
                  ElevatedButton(
                    onPressed: _loading ? null : _acceptChanges,
                    style: ElevatedButton.styleFrom(backgroundColor: Colors.green, foregroundColor: Colors.white),
                    child: const Text('Accept'),
                  ),
                ],
              ),
            ],
          ],
        ),
      ),
            // Terminal Tab
            TerminalScreen(
              serverUrl: _serverController.text,
              token: _tokenController.text,
              projectRoot: '.',
            ),
            // Preview Tab
            Column(
              children: [
                Padding(
                  padding: const EdgeInsets.all(8.0),
                  child: Row(
                    children: [
                      Expanded(
                        child: TextField(
                          controller: _previewUrlController,
                          decoration: const InputDecoration(
                            labelText: 'Preview URL',
                            hintText: 'http://100.x.x.x:3000',
                            border: OutlineInputBorder(),
                            isDense: true,
                          ),
                          keyboardType: TextInputType.url,
                        ),
                      ),
                      const SizedBox(width: 8),
                      IconButton(
                        icon: const Icon(Icons.refresh),
                        onPressed: _loadPreview,
                      ),
                    ],
                  ),
                ),
                if (_previewLoading) const LinearProgressIndicator(),
                if (_previewError != null)
                  Padding(
                    padding: const EdgeInsets.all(8.0),
                    child: Text(_previewError!, style: const TextStyle(color: Colors.red)),
                  ),
                Expanded(
                  child: WebViewWidget(controller: _webViewController),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
