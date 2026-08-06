import 'package:flutter/material.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

class TerminalScreen extends StatefulWidget {
  final String serverUrl;
  final String token;
  final String projectRoot;

  const TerminalScreen({
    super.key,
    required this.serverUrl,
    required this.token,
    required this.projectRoot,
  });

  @override
  State<TerminalScreen> createState() => _TerminalScreenState();
}

class _TerminalScreenState extends State<TerminalScreen> {
  final _inputController = TextEditingController();
  final ScrollController _scrollController = ScrollController();
  final List<String> _output = [];
  WebSocketChannel? _channel;
  bool _connected = false;

  @override
  void initState() {
    super.initState();
    _connect();
  }

  void _connect() {
    try {
      final wsUrlStr = '${widget.serverUrl.replaceFirst('http', 'ws')}/ws/terminal?token=${widget.token}';
      _channel = WebSocketChannel.connect(Uri.parse(wsUrlStr));
      
      setState(() {
        _connected = true;
        _output.add('Connected to terminal.\n');
      });

      _channel!.stream.listen((message) {
        setState(() {
          _output.add(message.toString());
        });
        _scrollToBottom();
      }, onDone: () {
        if (mounted) {
          setState(() {
            _connected = false;
            _output.add('\n[Connection closed]\n');
          });
        }
      }, onError: (e) {
        if (mounted) {
          setState(() {
            _connected = false;
            _output.add('\n[Error: $e]\n');
          });
        }
      });
    } catch (e) {
      setState(() {
        _connected = false;
        _output.add('Failed to connect: $e\n');
      });
    }
  }

  @override
  void dispose() {
    _channel?.sink.close();
    _inputController.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollController.hasClients) {
        _scrollController.animateTo(
          _scrollController.position.maxScrollExtent,
          duration: const Duration(milliseconds: 100),
          curve: Curves.easeOut,
        );
      }
    });
  }

  void _sendCommand() {
    if (!_connected || _inputController.text.isEmpty) return;
    final cmd = _inputController.text;
    _inputController.clear();
    
    _channel?.sink.add('$cmd\n');
  }

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        Expanded(
          child: Container(
            color: Colors.black,
            width: double.infinity,
            padding: const EdgeInsets.all(8.0),
            child: SingleChildScrollView(
              controller: _scrollController,
              child: Text(
                _output.join(''),
                style: const TextStyle(
                  color: Colors.greenAccent,
                  fontFamily: 'monospace',
                  fontSize: 12,
                ),
              ),
            ),
          ),
        ),
        Container(
          color: Colors.grey.shade900,
          padding: const EdgeInsets.all(8.0),
          child: Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _inputController,
                  style: const TextStyle(color: Colors.white, fontFamily: 'monospace'),
                  decoration: const InputDecoration(
                    hintText: 'Enter command...',
                    hintStyle: TextStyle(color: Colors.grey),
                    border: InputBorder.none,
                    isDense: true,
                  ),
                  onSubmitted: (_) => _sendCommand(),
                ),
              ),
              IconButton(
                icon: const Icon(Icons.send, color: Colors.blueAccent),
                onPressed: _sendCommand,
              ),
            ],
          ),
        ),
      ],
    );
  }
}
