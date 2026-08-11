import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

class FolderBrowserScreen extends StatefulWidget {
  final String baseUrl;
  final String token;

  const FolderBrowserScreen({
    super.key,
    required this.baseUrl,
    required this.token,
  });

  @override
  State<FolderBrowserScreen> createState() => _FolderBrowserScreenState();
}

class _FolderBrowserScreenState extends State<FolderBrowserScreen> {
  String _currentPath = '';
  List<dynamic> _folders = [];
  bool _loading = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _fetchFolders();
  }

  Future<void> _fetchFolders([String? path]) async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final query = path != null ? '?path=${Uri.encodeComponent(path)}' : '';
      final res = await http.get(
        Uri.parse('${widget.baseUrl}/browse-folders$query'),
        headers: {'X-API-Token': widget.token, 'Connection': 'close'},
      );
      if (res.statusCode == 200) {
        final data = jsonDecode(res.body) as Map<String, dynamic>;
        setState(() {
          _currentPath = data['current_path'] as String;
          _folders = data['folders'] as List<dynamic>;
        });
      } else {
        final data = jsonDecode(res.body);
        setState(() => _error = data['detail'] ?? 'Error ${res.statusCode}');
      }
    } catch (e) {
      setState(() => _error = 'Failed to load folders: $e');
    } finally {
      setState(() => _loading = false);
    }
  }

  Future<void> _selectProject() async {
    if (_currentPath.isEmpty) return;
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final res = await http.post(
        Uri.parse('${widget.baseUrl}/project'),
        headers: {
          'Content-Type': 'application/json',
          'X-API-Token': widget.token,
        },
        body: jsonEncode({'path': _currentPath}),
      );
      if (res.statusCode == 200) {
        if (!mounted) return;
        Navigator.pop(context, true); // true = project changed
      } else {
        final data = jsonDecode(res.body);
        setState(() => _error = data['detail'] ?? 'Error ${res.statusCode}');
      }
    } catch (e) {
      setState(() => _error = 'Failed to set project: $e');
    } finally {
      setState(() => _loading = false);
    }
  }

  Future<void> _createFolder(String name) async {
    if (name.isEmpty) return;
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final res = await http.post(
        Uri.parse('${widget.baseUrl}/create-folder'),
        headers: {
          'Content-Type': 'application/json',
          'X-API-Token': widget.token,
        },
        body: jsonEncode({
          'parent_path': _currentPath,
          'folder_name': name,
        }),
      );
      if (res.statusCode == 200) {
        await _fetchFolders(_currentPath);
      } else {
        final data = jsonDecode(res.body);
        setState(() => _error = data['detail'] ?? 'Error ${res.statusCode}');
      }
    } catch (e) {
      setState(() => _error = 'Failed to create folder: $e');
    } finally {
      setState(() => _loading = false);
    }
  }

  void _showCreateFolderDialog() {
    final controller = TextEditingController();
    showDialog(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('New Folder'),
        content: TextField(
          controller: controller,
          decoration: const InputDecoration(
            hintText: 'Folder name',
            border: OutlineInputBorder(),
          ),
          autofocus: true,
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context),
            child: const Text('Cancel'),
          ),
          ElevatedButton(
            onPressed: () {
              Navigator.pop(context);
              _createFolder(controller.text.trim());
            },
            child: const Text('Create'),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('Browse Folders'),
        actions: [
          IconButton(
            icon: const Icon(Icons.create_new_folder),
            onPressed: _loading ? null : _showCreateFolderDialog,
            tooltip: 'New Folder',
          ),
        ],
      ),
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Container(
            padding: const EdgeInsets.all(12),
            color: Colors.grey.shade200,
            child: Text(
              _currentPath,
              style: const TextStyle(fontWeight: FontWeight.w600, fontSize: 13),
            ),
          ),
          if (_error != null)
             Padding(
              padding: const EdgeInsets.all(8.0),
              child: Text(_error!, style: const TextStyle(color: Colors.red)),
            ),
          if (_loading) const LinearProgressIndicator(),
          Expanded(
            child: ListView.builder(
              itemCount: _folders.length,
              itemBuilder: (context, index) {
                final folder = _folders[index] as Map<String, dynamic>;
                return ListTile(
                  leading: const Icon(Icons.folder, color: Colors.amber),
                  title: Text(folder['name'] as String),
                  onTap: () => _fetchFolders(folder['path'] as String),
                );
              },
            ),
          ),
          Padding(
            padding: const EdgeInsets.all(16.0),
            child: ElevatedButton(
              style: ElevatedButton.styleFrom(
                padding: const EdgeInsets.symmetric(vertical: 16),
              ),
              onPressed: _loading || _currentPath.isEmpty ? null : _selectProject,
              child: const Text('Select This Folder as Project'),
            ),
          ),
        ],
      ),
    );
  }
}
